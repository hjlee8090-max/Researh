#!/usr/bin/env python3
"""lessons.md 의 '미반영 교훈'이 policy.json / prompts 에 실제 반영됐는지 자동 대조한다(v2.5).

배경: 자기보완 루프가 교훈을 lessons.md 에 '기록'은 하지만 policy/prompt 에 '강제'하지
못해 같은 실수가 재발했다(2026-05-29 에 등록한 '지정학 진행형 게이트' 룰이 2026-06-02 에
미적용 — lessons.md 본인이 "명문화 필요"라고 적었음에도 드롭됨). 이 스크립트는 그 갭을
매 감사·매주 정책리뷰에서 표면화한다.

탐지 방식(고정밀, 저-오탐):
1) lessons.md 에서 작성자가 직접 남긴 '미해결 마커'(명문화 필요·미적용·반영 필요·등록 필요 등)
   가 있는 줄을 찾는다 — 이건 시스템이 스스로 "아직 안 됐다"고 적은 자백이다.
2) 그 줄에서 '신호'(따옴표/꺾쇠 안 문구, 백틱 토큰, snake_case·dotted 식별자)를 추출한다.
3) policy.json + 모든 prompts/*.md 를 합친 haystack 에서 그 신호가 발견되면 '이미 반영됨'으로
   강등(append-only lessons 의 과거 마커가 영구 오탐이 되는 것을 방지), 하나도 없으면 '미반영'.
4) 같은 줄/섹션에 '반복 마커'(⚠️·연속·반복·재발·2회·3회…)가 있으면 hard(강제 대상), 아니면 soft.
5) (2026-12-13) policy/prompts 에 없어도 그 신호가 가설 원장(state/policy_freeze.json.backlog)에 등록돼 있으면
   'registered_hypothesis' 로 분류한다 — 처리된 것으로 보고 hard/soft 에서 뺀다. 교훈의 처리 경로가
   '문구 추가'에서 '가설 등록 → 측정 → 판정'(scripts/check_hypotheses.py)으로 바뀌었기 때문이다.

출력: state/lessons_applied.json
종료코드: 기본 0(어드바이저리). 환경변수 LESSONS_ENFORCE 가 truthy 이고 hard 미반영이 있으면 1
(CI 에서 하드 차단하고 싶을 때만). 표준 라이브러리만 사용.
"""
from __future__ import annotations

import json
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
KST = timezone(timedelta(hours=9))
LESSONS_PATH = ROOT / "state" / "lessons.md"
OUT_PATH = ROOT / "state" / "lessons_applied.json"

# 작성자가 "아직 policy/prompt 에 반영 안 됨"을 직접 표시한 마커(고정밀 신호).
# (2026-08-11 P1-b) "확장 필요" 추가 — 7/31 지수-대형주 정합성 건이 이 표현을 써서
# 2주간 기계 대조의 영구 사각이었다(검토 리포트 §2-3 갭 1: 자기인지-미반영-미탐지).
UNRESOLVED_MARKERS = [
    "명문화 필요", "미적용", "미반영", "반영 필요", "도입 필요", "등록 필요",
    "추가 필요", "절차 필요", "개선 필요", "확장 필요", "체계 부재", "시스템 부재",
]
# 반복/재발 신호 — 있으면 hard(우선 강제)로 승격.
REPEAT_MARKERS = ["⚠️", "연속", "반복", "재발", "2회", "3회", "4회", "2건째", "3건째", "재차", "또"]

# --- P1 C-1 (2026-08-13, docs/plan_removal_exclusion.md §5-C) — expiry 등록 게이트(warn) ---
# 차단·상한 류 '다음 적용 룰'은 (expiry: YYYY-MM-DD) 표기 의무(policy.lessons_rule_sunset 기본
# 5거래일). 제도(v2.11)만 있고 등록이 0건이라 일몰 심사 대상이 늘 비어 있었다(2026-08-09 리뷰 실측).
# build_lessons_index.py 와 동일 계약 — 발효일 이전 섹션은 그랜드파더.
RULE_INTRO_RE = re.compile(
    r"\*{0,2}(?:다음 적용 룰|다음 진입[^\n:：]*?시 반영할 룰)\*{0,2}[:：][ \t]*([^\n]+)")
EXPIRY_RE = re.compile(r"\(\s*(?:expiry|만료)\s*[:：]?\s*(\d{4}-\d{2}-\d{2})\s*\)")
SUNSET_KEYWORDS = ("차단", "보류", "금지", "상한", "캡", "축소", "냉각", "제한")
SUNSET_MANDATE_SINCE = "2026-08-13"
SECTION_DATE_RE = re.compile(r"(\d{4}-\d{2}-\d{2})")


def scan_sunset_unregistered(sections: list[dict]) -> list[dict]:
    out: list[dict] = []
    for sec in sections:
        dm = SECTION_DATE_RE.search(sec["title"])
        sec_date = dm.group(1) if dm else ""
        if sec_date < SUNSET_MANDATE_SINCE:
            continue
        for line in sec["lines"]:
            m = RULE_INTRO_RE.search(line)
            if not m:
                continue
            rule = m.group(1).strip()
            if any(k in rule for k in SUNSET_KEYWORDS) and not EXPIRY_RE.search(rule):
                out.append({"section": sec["title"], "rule": rule[:200],
                            "why": "차단·상한 류 룰 — (expiry: YYYY-MM-DD) 미표기 "
                                   "(기본 5거래일, policy.lessons_rule_sunset)"})
    return out

HEADER_RE = re.compile(r"^###\s+(.+?)$")
# (2026-08-11) 볼드 카운터(`**34건**`) 미판독 교정 — build_lessons_index.py 와 동일 계약.
COUNTER_LINE_RE = re.compile(r"^-\s*\*{0,2}(.+?)\*{0,2}\s*[:：]\s*\*{0,2}(\d[\d,]*)\s*건")
# 신호 추출: 따옴표/꺾쇠 안 문구, 백틱 토큰, snake_case/dotted 식별자(영문).
QUOTED_RE = re.compile(r"[\"'“”‘’「『]([^\"'“”‘’」』]{3,40})[\"'“”‘’」』]")
BACKTICK_RE = re.compile(r"`([^`]+)`")
IDENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_.]{3,}")
# 신호로 쓰기엔 너무 흔한 토큰(오탐 유발) 제외.
STOP_SIGNALS = {
    "lessons.md", "policy.json", "prompt", "prompts", "routine", "https", "http",
    "naver", "yahoo", "kospi", "kst", "https.www", "www.tradingkey.com",
}


def split_sections(text: str) -> list[dict]:
    sections: list[dict] = []
    current: dict = {"title": "(preamble)", "lines": []}
    for raw in text.splitlines():
        m = HEADER_RE.match(raw)
        if m:
            sections.append(current)
            current = {"title": m.group(1).strip(), "lines": []}
        else:
            current["lines"].append(raw)
    sections.append(current)
    return sections


def parse_counter(text: str) -> dict[str, int]:
    counters: dict[str, int] = {}
    in_block = False
    for line in text.splitlines():
        if "누적 패턴 카운터" in line:
            in_block = True
            continue
        if in_block:
            if line.startswith("## "):
                break
            m = COUNTER_LINE_RE.match(line)
            if m:
                name = m.group(1).strip().strip("*").strip()
                counters[name] = int(m.group(2).replace(",", ""))
    return counters


def extract_signals(line: str) -> tuple[list[str], list[str]]:
    """줄에서 반영 여부 대조 신호를 뽑는다. (strong, weak) 반환.

    strong = 따옴표/꺾쇠 안 문구 + 백틱 토큰 — 룰의 '실질 내용'이라 반영 판정에 신뢰할 수 있다.
    weak   = 맨몸 식별자(예: policy_patch_review, lessons.md, Nasdaq) — 단순 상호참조일 때가 많아
             반영 판정(resolution)에 쓰면 오탐(이미 반영됨)이 생긴다. 맥락 표시용으로만 보존한다.
    """
    def _dedup(items: list[str]) -> list[str]:
        seen: set[str] = set()
        out: list[str] = []
        for s in items:
            s = s.strip()
            key = s.lower()
            if not s or len(s) < 3 or key in STOP_SIGNALS or key in seen:
                continue
            seen.add(key)
            out.append(s)
        return out

    strong: list[str] = []
    for rx in (QUOTED_RE, BACKTICK_RE):
        strong.extend(rx.findall(line))
    weak = IDENT_RE.findall(line)
    return _dedup(strong), _dedup(weak)


def signal_in_haystack(signal: str, haystack: str) -> bool:
    """신호가 policy+prompts 본문에 등장하는지(대소문자 무시). 식별자는 부분일치, 문구는 그대로."""
    return signal.lower() in haystack


def build_haystack() -> tuple[str, list[str]]:
    """반영 판정용 haystack(소문자)과 그 구성 파일 목록.

    haystack = policy.json + changelog·rationale 전문(docs 분리분) + 모든 prompts/*.md.
    compact_state.py 가 policy.changelog 를 docs/policy_changelog.md 로 이관하고,
    P1 D(v2.32, docs/plan_removal_exclusion.md §5-D)가 policy 의 이력 산문을
    docs/policy_rationale.md 로 이관하므로, 이관분에만 남은 반영 신호가
    '미반영' 오탐이 되지 않도록 함께 grep 한다(2026-06-12 changelog 분리와 동일 조건).
    compact_state.compact_lessons_sections 도 같은 함수로 미해결 줄을 판정한다(단일 계약).
    """
    parts: list[str] = []
    haystack_files: list[str] = []
    for rel in ("config/policy.json", "docs/policy_changelog.md", "docs/policy_rationale.md"):
        path = ROOT / rel
        if path.exists():
            parts.append(path.read_text(encoding="utf-8"))
            haystack_files.append(rel)
    for p in sorted((ROOT / "prompts").glob("*.md")):
        parts.append(p.read_text(encoding="utf-8"))
        haystack_files.append(f"prompts/{p.name}")
    return "\n".join(parts).lower(), haystack_files


def build_hypothesis_haystack() -> str:
    """가설 원장(state/policy_freeze.json.backlog) 전문(소문자). 등록된 교훈은 '처리됨'으로 본다.

    build_haystack 과 분리한 이유: compact_state 의 lessons 이관은 build_haystack 만 쓴다 —
    가설로 등록만 된(아직 판정 전) 교훈 줄이 lessons.md 에서 이관돼 사라지지 않게 한다.
    """
    path = ROOT / "state" / "policy_freeze.json"
    try:
        backlog = json.loads(path.read_text(encoding="utf-8")).get("backlog") or []
    except (OSError, json.JSONDecodeError, AttributeError):
        return ""
    return json.dumps(backlog, ensure_ascii=False).lower()


def main() -> int:
    if not LESSONS_PATH.exists():
        print(json.dumps({"error": f"{LESSONS_PATH} 없음"}, ensure_ascii=False))
        return 1
    text = LESSONS_PATH.read_text(encoding="utf-8")

    haystack, haystack_files = build_haystack()
    hypo_haystack = build_hypothesis_haystack()

    sections = split_sections(text)
    counter = parse_counter(text)

    hard: list[dict] = []
    soft: list[dict] = []
    manual: list[dict] = []
    resolved: list[dict] = []
    registered: list[dict] = []

    for sec in sections:
        body = "\n".join(sec["lines"])
        section_has_repeat = any(rm in body for rm in REPEAT_MARKERS)
        for line in sec["lines"]:
            if not any(mk in line for mk in UNRESOLVED_MARKERS):
                continue
            strong, weak = extract_signals(line)
            # 반영 판정은 strong(따옴표/백틱 = 룰 실질 내용) 신호만 신뢰한다.
            # weak(맨몸 식별자)는 상호참조 오탐을 막기 위해 resolution 에서 제외(맥락용 보존).
            matched = [s for s in strong if signal_in_haystack(s, haystack)]
            item = {
                "section": sec["title"],
                "marker_line": line.strip()[:300],
                "strong_signals": strong,
                "weak_signals": weak,
                "matched_signals": matched,
            }
            line_repeat = section_has_repeat or any(rm in line for rm in REPEAT_MARKERS)
            if matched:
                # strong 신호가 policy/prompt 에 이미 존재 → 사실상 반영됨(과거 마커 잔존).
                item["status"] = "likely_applied"
                resolved.append(item)
            elif hypo_haystack and any(signal_in_haystack(s, hypo_haystack) for s in strong):
                # 문구는 없지만 가설 원장에 등록됨 → 측정·판정 대기(문구 추가를 강제하지 않는다).
                item["status"] = "registered_hypothesis"
                item["matched_signals"] = [s for s in strong if signal_in_haystack(s, hypo_haystack)]
                registered.append(item)
            elif not strong:
                # 대조할 앵커(따옴표/백틱 신호)가 없어 자동 검증 불가 → 사람이 판단(어드바이저리).
                # 앵커 없는 줄을 hard 로 두면 codify 해도 영구 false-HARD 가 되므로 manual 로 분리한다.
                item["status"] = "manual_review"
                item["why"] = "대조 앵커(따옴표/백틱 신호) 없음 — 자동 검증 불가, sunday_policy_review 에서 수동 확인"
                manual.append(item)
            elif line_repeat:
                item["status"] = "unapplied_hard"
                item["why"] = "반복/재발 마커 + 미해결 마커 + 앵커 미발견 — 가설 원장 등록 필요(문구 추가가 아니라 등록·측정·판정)"
                hard.append(item)
            else:
                item["status"] = "unapplied_soft"
                item["why"] = "미해결 마커 + 앵커 미발견 — policy/prompts·가설 원장 어디에도 없음"
                soft.append(item)

    repeated_3plus = {k: v for k, v in counter.items() if v >= 3}
    sunset_unregistered = scan_sunset_unregistered(sections)

    out = {
        "as_of": datetime.now(KST).isoformat(timespec="seconds"),
        "lessons_path": "state/lessons.md",
        "haystack_files": haystack_files,
        "open_items_hard": hard,
        "open_items_soft": soft,
        "open_items_manual": manual,
        "resolved_items": resolved,
        "registered_items": registered,
        "repeated_3plus": repeated_3plus,
        "sunset_unregistered": sunset_unregistered,
        "summary": {
            "hard": len(hard),
            "soft": len(soft),
            "manual_review": len(manual),
            "likely_applied": len(resolved),
            "registered_hypothesis": len(registered),
            "repeated_3plus": list(repeated_3plus),
            "sunset_unregistered": len(sunset_unregistered),
        },
    }
    OUT_PATH.parent.mkdir(exist_ok=True)
    OUT_PATH.write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    print(
        f"lessons_applied: hard={len(hard)} soft={len(soft)} manual={len(manual)} "
        f"applied={len(resolved)} registered={len(registered)} repeated_3plus={list(repeated_3plus)} "
        f"sunset_unregistered={len(sunset_unregistered)}"
    )
    for it in hard:
        print(f"  [HARD 미반영] {it['section']} :: {it['marker_line'][:120]}")
    for it in soft:
        print(f"  [soft 미반영] {it['section']} :: {it['marker_line'][:120]}")
    for it in sunset_unregistered:
        print(f"  [일몰 미등록] {it['section']} :: {it['rule'][:120]}")

    enforce = os.environ.get("LESSONS_ENFORCE", "").strip().lower() in ("1", "true", "yes", "on")
    if enforce and hard:
        print(f"LESSONS_ENFORCE — hard 미반영 {len(hard)}건으로 FAIL")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
