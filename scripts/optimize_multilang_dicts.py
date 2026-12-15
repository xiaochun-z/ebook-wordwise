#!/usr/bin/env python3
"""
Optimize all 12 non-EN/non-CN `wordwise-dict.<lang>.csv` files in a single pass
using Kaikki.org (English Wiktionary JSONL.gz) + ECDICT (stardict.db) for IPA & frequency.
"""

import argparse
import csv
import gzip
import json
import os
import re
import sqlite3
from collections import defaultdict

# Map project CSV suffix -> Wiktionary ISO 639-1 lang_code
LANG_MAP = {
    "ar": "ar",
    "de": "de",
    "es": "es",
    "fr": "fr",
    "hi": "hi",
    "jp": "ja",
    "ko": "ko",
    "pt": "pt",
    "ru": "ru",
    "th": "th",
    "ua": "uk",
    "vi": "vi",
}
WIKT_TO_CSV = {v: k for k, v in LANG_MAP.items()}
TARGET_WIKT_CODES = set(LANG_MAP.values())

STOP_WORDS = {
    "a", "an", "the", "and", "or", "but", "if", "then", "else", "when", "at", "by",
    "for", "with", "about", "against", "between", "into", "through", "during", "before",
    "after", "above", "below", "to", "from", "up", "down", "in", "out", "on", "off",
    "over", "under", "again", "further", "once", "here", "there", "where", "why", "how",
    "all", "any", "both", "each", "few", "more", "most", "other", "some", "such", "no",
    "nor", "not", "only", "own", "same", "so", "than", "too", "very", "s", "t", "can",
    "will", "just", "don", "should", "now", "i", "me", "my", "myself", "we", "our",
    "ours", "ourselves", "you", "your", "yours", "yourself", "yourselves", "he", "him",
    "his", "himself", "she", "her", "hers", "herself", "it", "its", "itself", "they",
    "them", "their", "theirs", "themselves", "what", "which", "who", "whom", "this",
    "that", "these", "those", "am", "is", "are", "was", "were", "be", "been", "being",
    "have", "has", "had", "having", "do", "does", "did", "doing", "would", "could",
    "of", "as", "until", "while", "one", "two", "three", "four", "five", "six", "seven",
    "eight", "nine", "ten", "yes", "ok", "oh", "ah", "mr", "mrs", "ms", "dr",
}


def normalize_ipa(p: str) -> str:
    if not p:
        return ""
    p = p.strip().strip("/[]")
    if not p:
        return ""
    for old, new in [
        ("\u04d9", "\u0259"),
        ("^", "ɡ"),
        (":", "ː"),
        ("'", "ˈ"),
        (",", "ˌ"),
        ("5", "ˈ"),
        ("7", "ˌ"),
    ]:
        p = p.replace(old, new)
    return f"/{p}/"


def calc_hint_level(collins: int, oxford: int, tag: str, bnc: int, frq: int) -> int:
    tags = set((tag or "").split())
    if oxford == 1 or "zk" in tags:
        return 5
    if "gk" in tags or (collins and collins >= 4):
        return 4
    if "cet4" in tags or (collins and collins == 3):
        return 3
    if "cet6" in tags or "ielts" in tags or "toefl" in tags or (collins and collins == 2):
        return 2
    rank = min([r for r in (bnc, frq) if r and r > 0], default=999999)
    if rank <= 3000:
        return 5
    if rank <= 6000:
        return 4
    if rank <= 12000:
        return 3
    if rank <= 22000:
        return 2
    return 1


def format_defs(words_list, csv_lang):
    sep = "、" if csv_lang in ("jp",) else ", "
    short_chosen = [words_list[0]]
    if len(words_list) > 1 and len(short_chosen[0]) <= 10 and len(short_chosen[0]) + len(words_list[1]) <= 22:
        short_chosen.append(words_list[1])
    short_def = sep.join(short_chosen)
    if len(short_def) > 28:
        short_def = short_def[:27] + "…"
    full_def = sep.join(words_list[:4])
    if len(full_def) > 64:
        full_def = full_def[:63] + "…"
    return short_def, full_def


def main():
    parser = argparse.ArgumentParser(description="Optimize all 12 multilingual wordwise CSVs using Kaikki.org + ECDICT")
    parser.add_argument(
        "--resources",
        default=r"e:\repos\ebook-wordwise\src-tauri\resources",
        help="Resources directory containing wordwise-dict.<lang>.csv",
    )
    parser.add_argument(
        "--kaikki",
        default=r"C:\Users\xiaoc\.gemini\antigravity\brain\6bee1c1e-eaa2-4ff6-9676-a12a0b037e52\scratch\kaikki-en.jsonl.gz",
        help="Path to kaikki-en.jsonl.gz",
    )
    parser.add_argument(
        "--ecdict",
        default=r"C:\Users\xiaoc\.gemini\antigravity\brain\6bee1c1e-eaa2-4ff6-9676-a12a0b037e52\scratch\stardict.db",
        help="Path to ECDICT stardict.db",
    )
    args = parser.parse_args()

    # 1. Load ECDICT IPA + important word pool
    print("Loading ECDICT index...")
    conn = sqlite3.connect(args.ecdict)
    cur = conn.cursor()
    cur.execute("SELECT word, phonetic, collins, oxford, tag, bnc, frq FROM stardict")
    ecdict_ipa = {}
    important_meta = {}
    for word, phonetic, collins, oxford, tag, bnc, frq in cur:
        if not word:
            continue
        wl = word.lower().strip()
        if not wl:
            continue
        if phonetic and wl not in ecdict_ipa:
            ecdict_ipa[wl] = normalize_ipa(phonetic)
        if wl in STOP_WORDS or not re.match(r"^[a-z][a-z '\-]{1,45}$", wl) or len(wl.split()) > 5:
            continue
        is_imp = (
            (collins and collins > 0)
            or (oxford and oxford > 0)
            or (tag and tag.strip() != "")
            or (bnc and 0 < bnc <= 35000)
            or (frq and 0 < frq <= 35000)
        )
        if is_imp and wl not in important_meta:
            important_meta[wl] = calc_hint_level(collins or 0, oxford or 0, tag or "", bnc or 0, frq or 0)
    conn.close()
    print(f"ECDICT loaded: {len(ecdict_ipa):,} IPAs, {len(important_meta):,} important words.")

    # 2. Collect all existing words across one reference CSV (all 12 share the same 55k base)
    ref_csv = os.path.join(args.resources, "wordwise-dict.de.csv")
    base_words = set()
    with open(ref_csv, "r", encoding="utf-8", newline="") as f:
        r = csv.reader(f)
        next(r)
        for row in r:
            if len(row) >= 7:
                base_words.add(row[1].lower())
    wanted_words = base_words | set(important_meta.keys())
    print(f"Target English headword pool: {len(wanted_words):,}")

    # 3. Single-pass stream of Kaikki.org JSONL.gz
    print("Streaming Kaikki.org JSONL.gz (this takes ~1-2 min)...")
    # translations[csv_lang][en_word_lower] -> list of unique translation strings
    translations = {lang: defaultdict(list) for lang in LANG_MAP.keys()}
    lines_read = 0
    matched_entries = 0

    with gzip.open(args.kaikki, "rt", encoding="utf-8") as f:
        for line in f:
            lines_read += 1
            if '"translations"' not in line:
                continue
            try:
                obj = json.loads(line)
            except Exception:
                continue
            word = obj.get("word")
            if not word:
                continue
            wl = word.lower().strip()
            if wl not in wanted_words:
                continue

            # Collect top-level and sense-level translations
            trans_objs = list(obj.get("translations") or [])
            for sense in obj.get("senses") or []:
                if sense.get("translations"):
                    trans_objs.extend(sense["translations"])
            if not trans_objs:
                continue

            matched_entries += 1
            for t in trans_objs:
                code = t.get("code") or t.get("lang_code")
                if code not in TARGET_WIKT_CODES:
                    continue
                tw = (t.get("word") or "").strip()
                if not tw or len(tw) > 35:
                    continue
                csv_lang = WIKT_TO_CSV[code]
                lst = translations[csv_lang][wl]
                if len(lst) < 4 and tw not in lst:
                    lst.append(tw)

    print(f"Kaikki parsed: {lines_read:,} lines, {matched_entries:,} matched entries.")

    # 4. Optimize each of the 12 language CSVs
    print("\nLang | Before  | After   | Wikt Upgraded | New Added | IPA Coverage")
    print("-" * 72)
    for csv_lang in sorted(LANG_MAP.keys()):
        csv_path = os.path.join(args.resources, f"wordwise-dict.{csv_lang}.csv")
        if not os.path.exists(csv_path):
            continue

        orig_rows = []
        seen = set()
        with open(csv_path, "r", encoding="utf-8", newline="") as f:
            r = csv.reader(f)
            next(r)
            for row in r:
                if len(row) >= 7:
                    orig_rows.append(row)
                    seen.add(row[1].lower())

        lang_trans = translations[csv_lang]
        out_rows = []
        upgraded = 0
        ipa_count = 0

        for row in orig_rows:
            wl = row[1].lower()
            ph = row[2] or ecdict_ipa.get(wl, "")
            full_def = row[3]
            short_def = row[4]
            example = row[5]
            lvl = int(row[6])

            if wl in lang_trans and lang_trans[wl]:
                new_sd, new_fd = format_defs(lang_trans[wl], csv_lang)
                if new_sd:
                    short_def = new_sd
                    if not full_def or len(full_def) < len(new_fd):
                        full_def = new_fd
                    upgraded += 1

            if ph:
                ipa_count += 1
            out_rows.append([row[1], ph, full_def, short_def, example, lvl])

        # Add new high-value words that have Wiktionary translations
        added = 0
        for wl, lvl in sorted(important_meta.items()):
            if wl in seen or wl not in lang_trans or not lang_trans[wl]:
                continue
            sd, fd = format_defs(lang_trans[wl], csv_lang)
            if not sd:
                continue
            ph = ecdict_ipa.get(wl, "")
            if ph:
                ipa_count += 1
            out_rows.append([wl, ph, fd or sd, sd, "", lvl])
            seen.add(wl)
            added += 1

        with open(csv_path, "w", encoding="utf-8", newline="") as f:
            w = csv.writer(f)
            w.writerow(["id", "word", "phoneme", "full_def", "short_def", "example_sentence", "hint_level"])
            for idx, r in enumerate(out_rows, 1):
                w.writerow([idx, r[0], r[1], r[2], r[3], r[4], r[5]])

        print(
            f"{csv_lang:4s} | {len(orig_rows):7,d} | {len(out_rows):7,d} | "
            f"{upgraded:13,d} | {added:9,d} | {ipa_count/len(out_rows)*100:5.1f}%"
        )


if __name__ == "__main__":
    main()
