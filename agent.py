#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
番號整理 AI Agent v1.0
─────────────────────────────────────────────────────────────
功能：
  1. 掃描指定資料夾的影片檔
  2. 呼叫 Claude API 輔助判斷：
       - 模糊/特殊番號猜測
       - 自動決定是否需要分類（依資料夾規模與多樣性）
  3. 透過 subprocess 呼叫番號整理器.py 執行整理
  4. 完成後生成 JSON + 可讀文字報告

使用方式：
  CLI 模式：
    python agent.py --folder /path/to/videos
    python agent.py --folder /path/to/videos --auto   # 完全自動（不詢問確認）

  互動模式（不帶參數）：
    python agent.py

環境變數：
  ANTHROPIC_API_KEY=sk-ant-xxxxx   # 必填

相依：
  pip install requests beautifulsoup4 lxml anthropic
─────────────────────────────────────────────────────────────
"""

import os
import re
import sys
import json
import time
import shutil
import argparse
import subprocess
from pathlib import Path
from datetime import datetime

# ── 套件檢查 ──────────────────────────────────────
missing = []
try:
    import anthropic
except ImportError:
    missing.append("anthropic")
try:
    import requests
    from bs4 import BeautifulSoup
except ImportError:
    missing.append("requests beautifulsoup4 lxml")

if missing:
    print(f"❌ 缺少套件，請執行：pip install {' '.join(missing)}")
    sys.exit(1)

# ══════════════════════════════════════════════════
#  設定
# ══════════════════════════════════════════════════

ANTHROPIC_API_KEY = os.environ.get("ANTHROPIC_API_KEY", "")
MODEL             = "claude-sonnet-4-20250514"
AGENT_SCRIPT      = Path(__file__).parent / "番號整理器.py"

VIDEO_EXTENSIONS = {
    ".mp4", ".mkv", ".avi", ".wmv", ".mov",
    ".flv", ".m4v", ".ts", ".rmvb", ".rm", ".iso"
}

# 資料夾規模門檻：超過此數量才建議分類
CLASSIFY_THRESHOLD = 10

# ══════════════════════════════════════════════════
#  番號辨識（與整理器相同邏輯，Agent 層也需要）
# ══════════════════════════════════════════════════

FANHAO_PATTERNS = [
    r"(FC2[-_]PPV[-_]\d{5,8})",
    r"(caribbeancom[-_]\d{6}[-_]\d{3})",
    r"(carib[-_]\d{6}[-_]\d{3})",
    r"(1pon(?:do)?[-_]\d{6}[-_]\d{3})",
    r"(heyzo[-_]\d{4})",
    r"\b([A-Za-z]{2,7}[-_]\d{3,5})\b",
    r"\b([A-Za-z]{2,6}\d{3,5})\b",
]
COMPILED = [re.compile(p, re.IGNORECASE) for p in FANHAO_PATTERNS]
NOISE    = re.compile(
    r"(1080p|720p|480p|4K|FHD|HD|BluRay|x264|x265|HEVC|AAC|"
    r"uncensored|leaked|subtitle|chi|jap|eng|chs|cht)",
    re.IGNORECASE,
)


def extract_fanhao(filename: str) -> str | None:
    stem    = Path(filename).stem
    cleaned = NOISE.sub(" ", stem)
    for pat in COMPILED:
        m = pat.search(cleaned)
        if m:
            return m.group(1).replace("_", "-").upper()
    return None


# ══════════════════════════════════════════════════
#  Claude API 工具
# ══════════════════════════════════════════════════

def get_claude_client() -> anthropic.Anthropic:
    if not ANTHROPIC_API_KEY:
        print("❌ 未設定 ANTHROPIC_API_KEY 環境變數")
        print("   請執行：export ANTHROPIC_API_KEY=sk-ant-xxxxxx")
        sys.exit(1)
    return anthropic.Anthropic(api_key=ANTHROPIC_API_KEY)


def ai_guess_fanhao(client: anthropic.Anthropic, filename: str) -> str | None:
    """
    讓 Claude 猜測模糊/特殊格式的番號。
    回傳猜測的番號字串，或 None（無法猜測）。
    """
    prompt = f"""你是一個日本成人影片番號識別專家。
以下是一個影片檔名，請嘗試從中識別出番號。

番號規則：
- 常見格式：ABC-123、FC2-PPV-1234567、CARIB-010125-001、HEYZO-1234
- 可能含有雜訊：解析度、編碼、語言標籤等
- 若完全無法識別，回傳 null

檔名：{filename}

請只回傳 JSON，格式如下（不要有其他文字）：
{{"code": "PRED-400"}}
或
{{"code": null}}"""

    try:
        resp = client.messages.create(
            model=MODEL,
            max_tokens=100,
            messages=[{"role": "user", "content": prompt}],
        )
        text = resp.content[0].text.strip()
        # 清理可能的 markdown 包裝
        text = re.sub(r"```json|```", "", text).strip()
        data = json.loads(text)
        code = data.get("code")
        if code and isinstance(code, str) and len(code) >= 4:
            return code.replace("_", "-").upper()
        return None
    except Exception as e:
        print(f"  [AI猜測失敗] {e}")
        return None


def ai_decide_classify(client: anthropic.Anthropic, file_count: int, codes: list[str]) -> bool:
    """
    讓 Claude 決定這批檔案是否值得分類。
    回傳 True（分類）或 False（不分類）。
    """
    unique_prefixes = set()
    for c in codes:
        m = re.match(r"([A-Za-z]+)", c)
        if m:
            unique_prefixes.add(m.group(1).upper())

    prompt = f"""你是一個檔案整理助手。使用者有以下這批影片要整理：

- 檔案總數：{file_count} 個
- 不同廠牌/系列數：{len(unique_prefixes)} 種（{', '.join(sorted(unique_prefixes)[:10])}）
- 建議分類門檻：超過 {CLASSIFY_THRESHOLD} 個檔案

請判斷是否建議依女優名建立子資料夾分類。

判斷依據：
- 檔案數少（≤10）→ 不分類，平鋪即可
- 檔案數多（>10）且廠牌多樣 → 分類
- 廠牌單一 → 可不分類

只回傳 JSON（不要其他文字）：
{{"classify": true, "reason": "簡短原因"}}"""

    try:
        resp = client.messages.create(
            model=MODEL,
            max_tokens=150,
            messages=[{"role": "user", "content": prompt}],
        )
        text = resp.content[0].text.strip()
        text = re.sub(r"```json|```", "", text).strip()
        data = json.loads(text)
        classify = bool(data.get("classify", False))
        reason   = data.get("reason", "")
        print(f"  [AI決策] 分類={classify} | 原因：{reason}")
        return classify
    except Exception as e:
        print(f"  [AI決策失敗] {e}，預設依數量決定")
        return file_count > CLASSIFY_THRESHOLD


# ══════════════════════════════════════════════════
#  資料夾掃描
# ══════════════════════════════════════════════════

def scan_videos(folder: Path) -> list[Path]:
    skip = {"未識別", "已整理"}
    files = []
    for p in sorted(folder.iterdir(), key=lambda x: x.name):
        if p.is_dir() and p.name in skip:
            continue
        if p.is_file() and p.suffix.lower() in VIDEO_EXTENSIONS:
            if p.resolve() != Path(__file__).resolve():
                files.append(p)
    return files


# ══════════════════════════════════════════════════
#  呼叫整理器（subprocess 非互動模式）
# ══════════════════════════════════════════════════

def run_organizer(folder: Path, classify: bool) -> tuple[bool, str]:
    """
    以非互動模式呼叫 番號整理器.py。
    透過 stdin 傳入自動回答：分類選擇 + 執行確認。
    回傳 (成功, 輸出文字)。
    """
    if not AGENT_SCRIPT.exists():
        return False, f"找不到整理器腳本：{AGENT_SCRIPT}"

    # stdin 自動回答順序：
    #   1. 是否分類？  → y / n
    #   2. 確認執行？  → y
    answers = ("y\n" if classify else "n\n") + "y\n"

    # 複製整理器到目標資料夾（整理器需要在同目錄執行）
    target_script = folder / "番號整理器.py"
    copied = False
    if not target_script.exists():
        shutil.copy(str(AGENT_SCRIPT), str(target_script))
        copied = True

    try:
        result = subprocess.run(
            [sys.executable, str(target_script)],
            input=answers,
            capture_output=True,
            text=True,
            encoding="utf-8",
            cwd=str(folder),
            timeout=600,   # 10 分鐘上限
        )
        output = result.stdout + result.stderr
        success = result.returncode == 0
        return success, output
    except subprocess.TimeoutExpired:
        return False, "執行逾時（超過 10 分鐘）"
    except Exception as e:
        return False, str(e)
    finally:
        # 清理：若是暫時複製的腳本則刪除
        if copied and target_script.exists():
            target_script.unlink()


# ══════════════════════════════════════════════════
#  報告產生
# ══════════════════════════════════════════════════

def parse_output_stats(output: str) -> dict:
    """從整理器輸出解析數字統計"""
    stats = {"success": 0, "unknown": 0, "error": 0}
    m = re.search(r"成功\s*(\d+).*未識別\s*(\d+).*錯誤\s*(\d+)", output)
    if m:
        stats["success"] = int(m.group(1))
        stats["unknown"] = int(m.group(2))
        stats["error"]   = int(m.group(3))
    return stats


def generate_report(
    folder: Path,
    classify: bool,
    classify_reason: str,
    total_files: int,
    ai_guessed: list[dict],
    output: str,
    stats: dict,
) -> Path:
    """生成 JSON 報告到目標資料夾"""
    report = {
        "generated_at":   datetime.now().isoformat(),
        "folder":         str(folder),
        "total_files":    total_files,
        "classify_mode":  classify,
        "classify_reason": classify_reason,
        "ai_guessed_codes": ai_guessed,
        "results": stats,
        "raw_output": output,
    }
    report_path = folder / f"整理報告_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return report_path


def print_report(folder: Path, classify: bool, total: int, ai_guessed: list, stats: dict):
    print()
    print("═" * 62)
    print("  整理完成報告")
    print("═" * 62)
    print(f"  資料夾    ：{folder}")
    print(f"  總檔案數  ：{total}")
    print(f"  分類模式  ：{'依女優名分類' if classify else '不分類（平鋪）'}")
    print(f"  成功更名  ：{stats['success']} 個")
    print(f"  未識別    ：{stats['unknown']} 個（移至 未識別/）")
    print(f"  錯誤      ：{stats['error']} 個")
    if ai_guessed:
        print(f"  AI 猜測番號：{len(ai_guessed)} 個")
        for item in ai_guessed:
            print(f"    {item['original']} → {item['guessed']}")
    print("═" * 62)


# ══════════════════════════════════════════════════
#  Agent 主流程
# ══════════════════════════════════════════════════

def run_agent(folder: Path, auto_mode: bool = False):
    print("═" * 62)
    print("  番號整理 AI Agent v1.0")
    print("═" * 62)
    print(f"\n  目標資料夾：{folder}")

    if not folder.exists() or not folder.is_dir():
        print(f"\n❌ 資料夾不存在：{folder}")
        sys.exit(1)

    # ── 1. 掃描檔案 ──
    videos = scan_videos(folder)
    if not videos:
        print("\n⚠️  找不到影片檔，結束。")
        return

    print(f"\n  找到 {len(videos)} 個影片檔\n")

    # ── 2. 初始化 Claude client ──
    client = get_claude_client()

    # ── 3. 番號辨識 + AI 猜測兜底 ──
    print("─" * 62)
    print("  [步驟 1/3] 番號辨識")
    print("─" * 62)

    codes        = []  # 成功識別的番號
    ai_guessed   = []  # AI 猜測記錄
    unknown_files = [] # 連 AI 都猜不出來的

    for video in videos:
        code = extract_fanhao(video.name)
        if code:
            codes.append(code)
            print(f"  ✅ {video.name:<50} → {code}")
        else:
            print(f"  ❓ {video.name:<50} → 規則無法識別，詢問 AI...")
            guessed = ai_guess_fanhao(client, video.name)
            if guessed:
                codes.append(guessed)
                ai_guessed.append({"original": video.name, "guessed": guessed})
                print(f"     🤖 AI 猜測：{guessed}")
            else:
                unknown_files.append(video.name)
                print(f"     ❌ AI 也無法識別 → 將移至未識別/")

    # ── 4. AI 決定是否分類 ──
    print()
    print("─" * 62)
    print("  [步驟 2/3] AI 決定分類策略")
    print("─" * 62)

    classify        = ai_decide_classify(client, len(videos), codes)
    classify_reason = f"共 {len(videos)} 個檔案，AI 判斷{'建議' if classify else '不建議'}分類"

    if not auto_mode:
        print(f"\n  AI 建議：{'✅ 依女優名分類' if classify else '⬜ 不分類（平鋪）'}")
        ans = input("  接受此建議？直接 Enter 接受，或輸入 y/n 覆蓋：").strip().lower()
        if ans == "n":
            classify = not classify
            print(f"  已覆蓋為：{'分類' if classify else '不分類'}")

    # ── 5. 執行整理 ──
    print()
    print("─" * 62)
    print("  [步驟 3/3] 執行整理")
    print("─" * 62)

    if not auto_mode:
        confirm = input(f"\n  確認執行整理 {len(videos)} 個檔案？[Y/n]: ").strip().lower()
        if confirm == "n":
            print("  已取消。")
            return

    print(f"\n  呼叫整理器（分類={'是' if classify else '否'}）...")
    success, output = run_organizer(folder, classify)

    # ── 6. 報告 ──
    stats = parse_output_stats(output)
    print_report(folder, classify, len(videos), ai_guessed, stats)

    report_path = generate_report(
        folder, classify, classify_reason,
        len(videos), ai_guessed, output, stats
    )
    print(f"\n  📄 報告已存至：{report_path.name}")

    if not success:
        print(f"\n⚠️  整理器回傳非零退出碼，請檢查報告。")


# ══════════════════════════════════════════════════
#  CLI 入口
# ══════════════════════════════════════════════════

def main():
    parser = argparse.ArgumentParser(
        description="番號整理 AI Agent — 自動判斷、猜測、分類、整理",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
範例：
  python agent.py                          # 互動模式，手動輸入路徑
  python agent.py --folder /tmp/movies     # 指定資料夾
  python agent.py --folder /tmp/movies --auto  # 完全自動（無確認提示）

環境變數：
  ANTHROPIC_API_KEY=sk-ant-xxxxx  （必填）
        """,
    )
    parser.add_argument(
        "--folder", "-f",
        type=str,
        default=None,
        help="要整理的影片資料夾路徑",
    )
    parser.add_argument(
        "--auto", "-a",
        action="store_true",
        help="完全自動模式，不詢問任何確認",
    )
    args = parser.parse_args()

    if args.folder:
        folder = Path(args.folder).expanduser().resolve()
    else:
        print("番號整理 AI Agent")
        print("請輸入要整理的資料夾路徑（可直接拖曳資料夾到這裡）：")
        raw = input("> ").strip().strip("'\"")
        folder = Path(raw).expanduser().resolve()

    run_agent(folder, auto_mode=args.auto)


if __name__ == "__main__":
    main()
