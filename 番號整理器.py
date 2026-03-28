#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
番號整理器 v1.0
─────────────────────────────────────────────────────────────
功能：
  1. 掃描同資料夾內所有影片檔
  2. 從檔名自動辨識番號（支援 ABC-123、FC2-PPV、CARIB 等各種格式）
  3. 依序查詢 Javbus → Javdb，取得片名(前10字)、女優、日期
  4. 重新命名：「番號 片名前10字 女優1 女優2 日期.副檔名」
  5. 可選擇依女優分類資料夾（多女優歸第一位女優資料夾）
  6. 找不到資料的檔案 → 移至「未識別/」資料夾，不改名
  7. 執行前先顯示預覽，確認後才實際動檔

使用方式：
  把此程式放入要整理的資料夾，執行：
    python 番號整理器.py

相依套件安裝：
  pip install requests beautifulsoup4 lxml
─────────────────────────────────────────────────────────────
"""

import os
import re
import sys
import time
import shutil
from pathlib import Path
from collections import Counter

try:
    import requests
    from bs4 import BeautifulSoup
except ImportError:
    print("缺少相依套件，請先執行：pip install requests beautifulsoup4 lxml")
    sys.exit(1)

# ══════════════════════════════════════════════
#  設定區
# ══════════════════════════════════════════════

VIDEO_EXTENSIONS = {
    ".mp4", ".mkv", ".avi", ".wmv", ".mov",
    ".flv", ".m4v", ".ts", ".rmvb", ".rm", ".iso"
}

UNKNOWN_FOLDER = "未識別"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "zh-TW,zh;q=0.9,ja;q=0.8,en;q=0.7",
}

REQUEST_TIMEOUT = 15   # 秒
QUERY_INTERVAL  = 1.5  # 每筆查詢間隔（避免被封鎖）


# ══════════════════════════════════════════════
#  番號辨識
# ══════════════════════════════════════════════

FANHAO_PATTERNS = [
    r"(FC2[-_]PPV[-_]\d{5,8})",
    r"(caribbeancom[-_]\d{6}[-_]\d{3})",
    r"(carib[-_]\d{6}[-_]\d{3})",
    r"(1pon(?:do)?[-_]\d{6}[-_]\d{3})",
    r"(heyzo[-_]\d{4})",
    r"\b([A-Za-z]{2,7}[-_]\d{3,5})\b",
    r"\b([A-Za-z]{2,6}\d{3,5})\b",
]

COMPILED_PATTERNS = [re.compile(p, re.IGNORECASE) for p in FANHAO_PATTERNS]

NOISE_PATTERN = re.compile(
    r"(1080p|720p|480p|4K|FHD|HD|BluRay|x264|x265|HEVC|AAC|"
    r"uncensored|leaked|subtitle|chi|jap|eng|chs|cht)",
    re.IGNORECASE,
)


def extract_fanhao(filename: str):
    stem = Path(filename).stem
    cleaned = NOISE_PATTERN.sub(" ", stem)
    for pattern in COMPILED_PATTERNS:
        m = pattern.search(cleaned)
        if m:
            code = m.group(1).replace("_", "-").upper()
            return code
    return None


# ══════════════════════════════════════════════
#  爬蟲：Javbus
# ══════════════════════════════════════════════

def query_javbus(code: str):
    url = f"https://www.javbus.com/{code}"
    try:
        resp = requests.get(url, headers=HEADERS, timeout=REQUEST_TIMEOUT)
        if resp.status_code != 200:
            return None
        soup = BeautifulSoup(resp.text, "lxml")

        title_tag = soup.find("h3")
        title = title_tag.get_text(strip=True) if title_tag else ""
        title = re.sub(r"^[A-Z0-9][-A-Z0-9]*\s+", "", title).strip()

        date = ""
        for p in soup.select("p.header"):
            text = p.get_text()
            if "發行日期" in text or "発売日" in text or "Date" in text:
                m = re.search(r"(\d{4}[-/]\d{2}[-/]\d{2})", text)
                if m:
                    date = m.group(1).replace("/", "-")
                    break

        actresses = []
        for a in soup.select("a[href*='/star/']"):
            name = a.get_text(strip=True)
            if name and name not in actresses:
                actresses.append(name)

        if not title and not actresses:
            return None

        return {"title": title, "actresses": actresses, "date": date, "source": "Javbus"}

    except Exception:
        return None


# ══════════════════════════════════════════════
#  爬蟲：Javdb
# ══════════════════════════════════════════════

def query_javdb(code: str):
    search_url = f"https://javdb.com/search?q={code}&f=all"
    try:
        resp = requests.get(search_url, headers=HEADERS, timeout=REQUEST_TIMEOUT)
        if resp.status_code != 200:
            return None
        soup = BeautifulSoup(resp.text, "lxml")

        first = soup.select_one(".movie-list .item a")
        if not first:
            return None
        detail_url = "https://javdb.com" + first.get("href", "")

        time.sleep(0.5)
        resp2 = requests.get(detail_url, headers=HEADERS, timeout=REQUEST_TIMEOUT)
        if resp2.status_code != 200:
            return None
        soup2 = BeautifulSoup(resp2.text, "lxml")

        title_tag = soup2.select_one("h2.title strong")
        title = title_tag.get_text(strip=True) if title_tag else ""
        title = re.sub(r"^[A-Z0-9][-A-Z0-9]*\s+", "", title).strip()

        date = ""
        actresses = []
        for panel in soup2.select(".panel-block"):
            label = panel.select_one("strong")
            if not label:
                continue
            label_text = label.get_text(strip=True)

            if any(k in label_text for k in ("日期", "Date", "発売")):
                val = panel.select_one(".value")
                if val:
                    m = re.search(r"(\d{4}[-/]\d{2}[-/]\d{2})", val.get_text())
                    if m:
                        date = m.group(1).replace("/", "-")

            if any(k in label_text for k in ("演員", "Actor", "Cast", "出演")):
                for a in panel.select("a"):
                    name = a.get_text(strip=True)
                    if name and name not in actresses:
                        actresses.append(name)

        if not title and not actresses:
            return None

        return {"title": title, "actresses": actresses, "date": date, "source": "Javdb"}

    except Exception:
        return None


# ══════════════════════════════════════════════
#  查詢入口（Javbus 優先，失敗再 Javdb）
# ══════════════════════════════════════════════

def query_info(code: str):
    info = query_javbus(code)
    if info:
        return info
    time.sleep(QUERY_INTERVAL)
    return query_javdb(code)


# ══════════════════════════════════════════════
#  檔名工具
# ══════════════════════════════════════════════

ILLEGAL_CHARS = re.compile(r'[\\/:*?"<>|\t\n\r]')


def sanitize(text: str) -> str:
    text = ILLEGAL_CHARS.sub("", text)
    return re.sub(r"\s+", " ", text).strip()


def truncate_chars(text: str, max_chars: int = 10) -> str:
    """截取前 max_chars 個字元（不管全形半形）"""
    return text[:max_chars].strip()


def build_new_stem(code: str, info: dict) -> str:
    """組合：番號 片名前10字 女優1 女優2... 日期"""
    parts = [code.upper()]

    title = sanitize(info.get("title", ""))
    if title:
        parts.append(truncate_chars(title, 10))

    actresses = [sanitize(a) for a in info.get("actresses", []) if a]
    if actresses:
        parts.append(" ".join(actresses))

    date = info.get("date", "")
    if date:
        parts.append(date)

    return " ".join(parts)


# ══════════════════════════════════════════════
#  同番號多檔 → 加 _1 _2 編號
# ══════════════════════════════════════════════

def deduplicate_stems(plan: list) -> list:
    stem_count = Counter(item["new_stem"] for item in plan if item["new_stem"])
    stem_index = {}
    for item in plan:
        stem = item["new_stem"]
        if stem and stem_count[stem] > 1:
            idx = stem_index.get(stem, 1)
            item["new_stem"] = f"{stem}_{idx}"
            stem_index[stem] = idx + 1
    return plan


# ══════════════════════════════════════════════
#  掃描資料夾
# ══════════════════════════════════════════════

def scan_videos(folder: Path) -> list:
    this_script = Path(__file__).resolve()
    skip_names  = {UNKNOWN_FOLDER}
    files = []
    for p in sorted(folder.iterdir(), key=lambda x: x.name):
        if p.is_dir() and p.name in skip_names:
            continue
        if not p.is_file():
            continue
        if p.resolve() == this_script:
            continue
        if p.suffix.lower() in VIDEO_EXTENSIONS:
            files.append(p)
    return files


# ══════════════════════════════════════════════
#  互動工具
# ══════════════════════════════════════════════

def ask_yes_no(prompt: str, default: bool = True) -> bool:
    hint = "[Y/n]" if default else "[y/N]"
    while True:
        ans = input(f"{prompt} {hint}: ").strip().lower()
        if ans == "":
            return default
        if ans in ("y", "yes"):
            return True
        if ans in ("n", "no"):
            return False
        print("  請輸入 y 或 n")


# ══════════════════════════════════════════════
#  主流程
# ══════════════════════════════════════════════

def main():
    print("=" * 62)
    print("  番號整理器 v1.0  |  Javbus + Javdb 自動查詢重新命名")
    print("=" * 62)

    base_dir = Path(__file__).parent.resolve()
    print(f"\n工作目錄：{base_dir}\n")

    do_classify = ask_yes_no("是否依女優名分類資料夾？")

    video_files = scan_videos(base_dir)
    if not video_files:
        print("\n資料夾內找不到影片檔，結束。")
        return

    print(f"\n找到 {len(video_files)} 個影片，開始查詢...\n")
    print("-" * 62)

    # ── 查詢階段 ──
    plan = []
    for i, video in enumerate(video_files, 1):
        code = extract_fanhao(video.name)
        print(f"[{i:>3}/{len(video_files)}] {video.name}")

        if not code:
            print(f"         無法辨識番號 → 未識別\n")
            plan.append({"src": video, "code": None,
                         "new_stem": None, "info": None, "found": False})
            continue

        print(f"         番號：{code} | 查詢中...", end="", flush=True)
        info = query_info(code)
        time.sleep(QUERY_INTERVAL)

        if info:
            new_stem  = build_new_stem(code, info)
            actresses = info.get("actresses", [])
            source    = info.get("source", "?")
            print(f" [{source}]")
            print(f"         女優：{' '.join(actresses) or '未知'} | 日期：{info.get('date','?')}")
            print(f"         新名：{new_stem}{video.suffix}\n")
            plan.append({"src": video, "code": code,
                         "new_stem": new_stem, "info": info, "found": True})
        else:
            print(" 查無資料 → 未識別\n")
            plan.append({"src": video, "code": code,
                         "new_stem": None, "info": None, "found": False})

    # ── 處理同番號多檔 ──
    plan = deduplicate_stems(plan)

    # ── 摘要 ──
    found_n   = sum(1 for x in plan if x["found"])
    unknown_n = sum(1 for x in plan if not x["found"])
    print("=" * 62)
    print(f"  預覽：可更名 {found_n} 個 ／ 未識別 {unknown_n} 個")
    if do_classify:
        print(f"  分類模式：依女優名建立子資料夾")
    print("=" * 62)

    if not ask_yes_no("\n確認執行（實際更名/移動）？"):
        print("\n已取消，無任何變更。")
        return

    print()
    success = skipped = errors = 0

    for item in plan:
        src: Path = item["src"]

        # ── 未識別 → 移到未識別資料夾 ──
        if not item["found"]:
            unknown_dir = base_dir / UNKNOWN_FOLDER
            unknown_dir.mkdir(exist_ok=True)
            dst = unknown_dir / src.name
            n = 1
            while dst.exists():
                dst = unknown_dir / f"{src.stem}_{n}{src.suffix}"
                n += 1
            try:
                shutil.move(str(src), str(dst))
                print(f"  [未識別] {src.name}")
            except Exception as e:
                print(f"  [錯誤]   {src.name} | {e}")
                errors += 1
            skipped += 1
            continue

        # ── 找到資料 → 更名 ──
        info      = item["info"]
        new_stem  = item["new_stem"]
        suffix    = src.suffix.lower()
        actresses = info.get("actresses", [])

        if do_classify and actresses:
            folder_name = sanitize(actresses[0])
            target_dir  = base_dir / folder_name
        else:
            target_dir = base_dir

        target_dir.mkdir(parents=True, exist_ok=True)
        dst = target_dir / f"{new_stem}{suffix}"

        # 萬一衝突（理論上 deduplicate 已處理）
        n = 1
        while dst.exists():
            dst = target_dir / f"{new_stem}_{n}{suffix}"
            n += 1

        try:
            shutil.move(str(src), str(dst))
            rel = dst.relative_to(base_dir)
            print(f"  [OK] {src.name}")
            print(f"       → {rel}")
            success += 1
        except Exception as e:
            print(f"  [錯誤] {src.name} | {e}")
            errors += 1

    print()
    print("=" * 62)
    print(f"  完成！  成功 {success}  未識別 {skipped}  錯誤 {errors}")
    print("=" * 62)


if __name__ == "__main__":
    main()
