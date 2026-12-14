#!/usr/bin/env python3
"""Pipeline health audit for the KOSPI autoflow repository.

This script is intentionally dependency-free so Codex can run it locally and
GitHub Actions can run it without extra setup.
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
from datetime import datetime, time as dt_time, timedelta, timezone
from pathlib import Path

KST = timezone(timedelta(hours=9))


ROOT = Path(__file__).resolve().parent.parent


def read_json(path: Path):
    with path.open("r", encoding="utf-8") as f:
        return json.load(f)


def result(level: str, message: str) -> str:
    return f"[{level}] {message}"


def load_json(rel: str):
    """레포 루트 상대경로 JSON 을 안전 로드(없거나 깨지면 None)."""
    p = ROOT / rel
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def audit_json_files(messages: list[str]) -> dict[str, object]:
    data: dict[str, object] = {}
    for rel in [
        "config/policy.json",
        "config/weekly_plan.json",
        "config/watchlist.json",
        "config/portfolio.json",
        "config/candidates.json",
        "config/market_calendar.json",
    ]:
        path = ROOT / rel
        try:
            data[rel] = read_json(path)
            messages.append(result("OK", f"{rel} is valid JSON"))
        except Exception as exc:  # noqa: BLE001 - audit should report all parse failures
            messages.append(result("FAIL", f"{rel} is not valid JSON: {exc}"))
    return data


# 체결(매매) 액션 — ticker 필수. BUY_/SELL_ 변형은 reconcile_portfolio 분류와 동일하게 prefix 로 수용.
ALLOWED_TRADE_ACTIONS = {
    "BUY", "SELL", "TRAILING_STOP", "SCALE_IN", "SCALE_OUT",
}
# 비매매 기록 액션(점검·평가 마커) — ticker 없어도 정상 (예: HOLIDAY_EVAL 은 계좌 단위 기록).
# REPRICE: 목표가·손절가 조정 기록(체결 없음) — policy.reward_risk_management.
# rr_breach_forced_action(v2.26)이 3거래일 연속 R/R 미달 시 강제하는 3택 중 ①②의 산출물이다.
ALLOWED_NONTRADE_ACTIONS = {
    "HOLD", "EVAL", "EOD_EVAL", "OPEN_CHECK", "MIDDAY_CHECK", "CLOSE_CHECK",
    "HOLIDAY_EVAL", "DEFERRED", "WATCH", "REPRICE",
}


def is_known_action(action: str | None) -> bool:
    if not action:
        return False
    if action in ALLOWED_TRADE_ACTIONS or action in ALLOWED_NONTRADE_ACTIONS:
        return True
    # SELL_GIVE_BACK_STOP / SELL_ORANGE_STOP / BUY_PROBE 등 체결 변형 수용 (reconcile 과 정합)
    if action.startswith("BUY_") or action.startswith("SELL_"):
        return True
    # 관측·마커 계열 비매매 액션의 화이트리스트 추격전 종료 (INTRADAY_CHECK 13회 연속 WARN 방치 재발 방지):
    # _CHECK/_MARK/_EVAL 접미 액션은 점검·기록 마커로 수용한다. 매매 판정(is_trade_action)에는 불포함.
    return action.endswith("_CHECK") or action.endswith("_MARK") or action.endswith("_EVAL")


def is_trade_action(action: str | None) -> bool:
    if not action:
        return False
    return action in ALLOWED_TRADE_ACTIONS or action.startswith("BUY_") or action.startswith("SELL_")


def audit_trade_log(messages: list[str]) -> None:
    path = ROOT / "state" / "trade_log.jsonl"
    if not path.exists():
        messages.append(result("WARN", "state/trade_log.jsonl is missing"))
        return
    bad: list[str] = []
    issues: list[str] = []
    lines = path.read_text(encoding="utf-8").splitlines()
    entries: list[dict] = []
    for idx, line in enumerate(lines, start=1):
        if not line.strip():
            continue
        try:
            entry = json.loads(line)
        except json.JSONDecodeError as exc:
            bad.append(f"line {idx}: {exc}")
            continue
        if not isinstance(entry, dict):
            issues.append(f"line {idx}: 객체가 아님")
            continue
        action = entry.get("action")
        required = ("ts", "action", "ticker") if is_trade_action(action) else ("ts", "action")
        for field in required:
            if field not in entry:
                issues.append(f"line {idx}: '{field}' 누락")
        if action and not is_known_action(action):
            issues.append(f"line {idx}: 알 수 없는 action='{action}'")
        entries.append(entry)
    if bad:
        messages.append(result("FAIL", "trade_log has invalid JSONL entries: " + "; ".join(bad[:3])))
        return
    messages.append(result("OK", f"trade_log JSONL is valid ({len(lines)} lines)"))

    # 시간순 정렬 점검
    timestamps = [e.get("ts", "") for e in entries if e.get("ts")]
    sorted_ts = sorted(timestamps)
    if timestamps != sorted_ts:
        issues.append("ts 가 시간순으로 정렬되지 않음")

    # cash_after 단조 흐름 점검 (BUY → 감소, SELL/TRAILING_STOP → 증가)
    prev_cash: float | None = None
    for e in entries:
        cash = e.get("cash_after")
        action = e.get("action")
        if cash is None or not isinstance(cash, (int, float)):
            continue
        if prev_cash is not None:
            delta = cash - prev_cash
            is_buy = action == "BUY" or (isinstance(action, str) and action.startswith("BUY_"))
            is_sell = action in {"SELL", "TRAILING_STOP", "SCALE_OUT"} or (
                isinstance(action, str) and action.startswith("SELL_")
            )
            if is_buy and delta > 0:
                issues.append(f"BUY 인데 cash_after 가 증가 ({prev_cash}→{cash})")
            if is_sell and delta < 0:
                issues.append(f"{action} 인데 cash_after 가 감소 ({prev_cash}→{cash})")
        prev_cash = float(cash)

    if issues:
        for line in issues[:5]:
            messages.append(result("WARN", f"trade_log: {line}"))
    else:
        messages.append(result("OK", "trade_log 액션·정렬·cash 흐름 무결성 확인"))


def audit_weekly_alignment(data: dict[str, object], messages: list[str]) -> None:
    policy = data.get("config/policy.json") or {}
    weekly = data.get("config/weekly_plan.json") or {}
    portfolio = data.get("config/portfolio.json") or {}

    risk = policy.get("risk", {}) if isinstance(policy, dict) else {}
    objective = weekly.get("objective", {}) if isinstance(weekly, dict) else {}
    required = [
        "weekly_account_target_return_pct",
        "max_weekly_drawdown_pct",
        "max_single_trade_risk_pct_of_equity",
        "dynamic_exit_model",
    ]
    missing = [k for k in required if k not in risk]
    if missing:
        messages.append(result("FAIL", "policy.risk missing weekly fields: " + ", ".join(missing)))
    else:
        messages.append(result("OK", "policy.risk has weekly/dynamic exit controls"))

    current_equity = portfolio.get("equity")
    target_equity = objective.get("target_equity")
    weekly_equity = objective.get("current_equity")
    if isinstance(current_equity, (int, float)) and isinstance(target_equity, (int, float)):
        gap = target_equity - current_equity
        messages.append(result("INFO", f"weekly target gap from portfolio equity: {gap:,.0f} KRW"))
        if isinstance(weekly_equity, (int, float)) and abs(weekly_equity - current_equity) > 1:
            messages.append(result("WARN", "weekly_plan objective.current_equity differs from portfolio.equity"))
    else:
        messages.append(result("WARN", "cannot compute weekly target gap"))

    theses = weekly.get("weekly_thesis", []) if isinstance(weekly, dict) else []
    if not theses:
        messages.append(result("FAIL", "weekly_plan.weekly_thesis is empty"))
    else:
        missing_linkage = [t.get("id", "?") for t in theses if not t.get("daily_linkage")]
        if missing_linkage:
            messages.append(result("WARN", "weekly theses missing daily_linkage: " + ", ".join(missing_linkage)))
        else:
            messages.append(result("OK", f"weekly_plan has {len(theses)} linked theses"))


def audit_reconciliation(messages: list[str]) -> None:
    """reconcile_portfolio.py 를 subprocess 로 실행하여 정합성 점검 결과를 audit 로 흡수."""
    script = ROOT / "scripts" / "reconcile_portfolio.py"
    if not script.exists():
        return
    proc = subprocess.run(
        [sys.executable, str(script)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    try:
        payload = json.loads(proc.stdout or "{}")
    except json.JSONDecodeError:
        messages.append(result("WARN", "reconcile_portfolio output 파싱 실패"))
        return
    issues = payload.get("issues", [])
    if proc.returncode == 0 and not issues:
        messages.append(result("OK", "trade_log ↔ portfolio.json 정합성 확인"))
    else:
        for issue in issues[:5]:
            messages.append(result("FAIL", f"reconcile: {issue}"))
        if not issues and proc.returncode != 0:
            messages.append(result("WARN", "reconcile 비정상 종료 (issue 미보고)"))


def holding_rr_threshold(policy: dict) -> tuple[float, str]:
    """보유 R/R 검토 임계 — 레짐 적응 하한(min_rr_by_tier)을 진입과 동일하게 따른다.

    고정 1.2 는 strong_bull 에서 승자 조기 청산 압력(6/10 구조 진단의 '조기청산 비용')을
    만들어 v2.11 과 모순 — tier 미확정/allocation 부재 시에만 review_holding_if_rr_below 폴백.
    """
    rrm = policy.get("reward_risk_management", {}) if isinstance(policy, dict) else {}
    fallback = rrm.get("review_holding_if_rr_below", 1.2) if isinstance(rrm, dict) else 1.2
    adaptive = rrm.get("regime_adaptive_rr", {}) if isinstance(rrm, dict) else {}
    by_tier = adaptive.get("min_rr_by_tier", {}) if isinstance(adaptive, dict) else {}
    if not (isinstance(adaptive, dict) and adaptive.get("enabled") and isinstance(by_tier, dict)):
        return float(fallback), "고정"
    try:
        allocation = read_json(ROOT / "state" / "allocation.json")
    except (OSError, json.JSONDecodeError):
        return float(fallback), "고정(allocation 부재)"
    tier = allocation.get("effective_tier") or allocation.get("tier")
    threshold = by_tier.get(tier)
    if isinstance(threshold, (int, float)):
        return float(threshold), f"tier={tier}"
    return float(fallback), "고정(tier 미확정)"


def audit_reward_risk(data: dict[str, object], messages: list[str]) -> None:
    """보유 종목의 R/R 하한 미달 여부 점검 — 레짐 적응 하한(진입과 동일 기준)."""
    policy = data.get("config/policy.json") or {}
    portfolio = data.get("config/portfolio.json") or {}
    watchlist = data.get("config/watchlist.json") or {}
    if not isinstance(policy, dict) or not isinstance(portfolio, dict) or not isinstance(watchlist, dict):
        return
    threshold, basis = holding_rr_threshold(policy)

    flagged: list[str] = []
    for pos in portfolio.get("positions", []):
        if not isinstance(pos, dict):
            continue
        ticker = pos.get("ticker")
        current = pos.get("current_price_approx")
        target = pos.get("target_price")
        stop = pos.get("stop_price")
        if not all(isinstance(v, (int, float)) for v in (current, target, stop)):
            continue
        if current <= stop or current >= target:
            continue
        rr = (target - current) / (current - stop)
        if rr < threshold:
            flagged.append(f"{ticker} R/R={rr:.2f}<{threshold}")
    if flagged:
        messages.append(result(
            "WARN",
            f"R/R 하한({threshold}, {basis}) 미만 보유 종목 — 18시에 목표가/손절가 재조정 필요: " + ", ".join(flagged),
        ))
    else:
        messages.append(result("OK", f"보유 종목 모두 R/R 하한({threshold}, {basis}) 이상"))


def audit_portfolio_heat(data: dict[str, object], messages: list[str]) -> None:
    """포트폴리오 heat(합산 open_risk) vs tier별 예산 점검 — 초과 무경보 재발 방지.

    근거: reports/2026-07-05-pipeline-counterfactual-research.md §③ — 6/30 바스켓 배치일
    heat 10.14%·7/1 10.51% 로 strong_bull 예산 9.0% 를 2영업일 초과했으나 audit 는
    R/R 만 지적하고 heat 는 침묵(사후 반사실 검증에서 발견). 공식은
    policy.risk.portfolio_heat.open_risk_formula(shares × max(0, 현재가 − 손절가))를 따르고,
    현재가는 market_snapshot last_close → portfolio current_price_approx 순으로 폴백한다.
    """
    policy = data.get("config/policy.json") or {}
    portfolio = data.get("config/portfolio.json") or {}
    if not isinstance(policy, dict) or not isinstance(portfolio, dict):
        return
    positions = [p for p in portfolio.get("positions", []) if isinstance(p, dict) and p.get("shares")]
    if not positions:
        messages.append(result("OK", "portfolio heat — 보유 0종목(해당 없음)"))
        return
    equity = portfolio.get("equity")
    if not isinstance(equity, (int, float)) or equity <= 0:
        messages.append(result("WARN", "portfolio heat 산출 불가 — portfolio.equity 누락/비정상"))
        return

    risk_cfg = policy.get("risk", {}) if isinstance(policy.get("risk"), dict) else {}
    budget_pct = risk_cfg.get("portfolio_heat_budget_pct_of_equity", 6.0)
    budget_basis = "고정"
    by_tier = risk_cfg.get("portfolio_heat_budget_by_tier")
    tier = None
    try:
        allocation = read_json(ROOT / "state" / "allocation.json")
        tier = allocation.get("effective_tier") or allocation.get("tier")
    except (OSError, json.JSONDecodeError):
        pass
    if isinstance(by_tier, dict) and isinstance(by_tier.get(tier), (int, float)):
        budget_pct = by_tier[tier]
        budget_basis = f"tier={tier}"

    snapshot_tickers: dict = {}
    try:
        snapshot = read_json(ROOT / "state" / "market_snapshot.json")
        if isinstance(snapshot.get("tickers"), dict):
            snapshot_tickers = snapshot["tickers"]
    except (OSError, json.JSONDecodeError):
        pass

    total = 0.0
    missing: list[str] = []
    for pos in positions:
        ticker = str(pos.get("ticker", ""))
        stop = pos.get("stop_price")
        snap = snapshot_tickers.get(ticker, {}) if isinstance(snapshot_tickers, dict) else {}
        price = snap.get("last_close") if isinstance(snap, dict) else None
        if not isinstance(price, (int, float)):
            price = pos.get("current_price_approx")
        shares = pos.get("shares")
        if not all(isinstance(v, (int, float)) for v in (price, stop, shares)):
            missing.append(ticker)
            continue
        total += shares * max(0.0, float(price) - float(stop))

    heat_pct = total / float(equity) * 100
    budget_krw = float(equity) * float(budget_pct) / 100
    detail = f"heat {total:,.0f}원={heat_pct:.2f}% vs 예산 {budget_pct}%({budget_krw:,.0f}원, {budget_basis})"
    if missing:
        detail += " ※가격/손절 결측 제외: " + ", ".join(missing)
    if heat_pct > float(budget_pct):
        messages.append(result(
            "WARN",
            f"portfolio heat 예산 초과 — {detail}. 신규 진입 보류 + 손절 상향(래칫)·부분익절로 open_risk 축소 필요"
            " (policy.risk.portfolio_heat.budget_rule)",
        ))
    else:
        messages.append(result("OK", f"portfolio heat 예산 내 — {detail}"))


def audit_thesis(data: dict[str, object], messages: list[str]) -> None:
    """watchlist.stocks[].thesis(thesis-tracker, Part B) 스키마·enum 정합 점검."""
    policy = data.get("config/policy.json") or {}
    watchlist = data.get("config/watchlist.json") or {}
    if not isinstance(policy, dict) or not isinstance(watchlist, dict):
        return
    cfg = policy.get("thesis", {}) if isinstance(policy.get("thesis"), dict) else {}
    if not cfg.get("enabled", True):
        return
    type_enum = set(cfg.get("invalidation_type_enum", ["매크로", "섹터", "개별", "가정오류"]))
    status_enum = set(cfg.get("status_enum", ["intact", "weakening", "invalidated"]))
    stocks = [s for s in watchlist.get("stocks", []) if isinstance(s, dict)]
    # 보유 정본은 portfolio.positions — watchlist.shares_held 결측(null) 시 보유 종목을
    # 미보유로 오판해 thesis 누락 검사가 통째로 침묵하던 구멍 보강 (2026-07-08)
    portfolio = data.get("config/portfolio.json") or {}
    held_tickers = {
        p.get("ticker")
        for p in (portfolio.get("positions", []) if isinstance(portfolio, dict) else [])
        if isinstance(p, dict) and (p.get("shares") or 0) > 0
    }
    held = [s for s in stocks if (s.get("shares_held") or 0) > 0 or s.get("ticker") in held_tickers]
    with_thesis = [s for s in stocks if isinstance(s.get("thesis"), dict)]
    problems: list[str] = []
    for s in with_thesis:
        th = s["thesis"]
        tk = s.get("ticker", "?")
        if th.get("status") not in status_enum:
            problems.append(f"{tk} status={th.get('status')}")
        for inv in th.get("invalidation", []):
            if not isinstance(inv, dict):
                problems.append(f"{tk} invalidation 항목 형식 오류")
                continue
            if inv.get("type") not in type_enum:
                problems.append(f"{tk} invalidation.type={inv.get('type')}")
            if not isinstance(inv.get("hard"), bool):
                problems.append(f"{tk} invalidation.hard 비불리언")
    held_no_thesis = [s.get("ticker") for s in held if not isinstance(s.get("thesis"), dict)]
    if problems:
        messages.append(result("FAIL", "watchlist thesis 스키마 오류: " + "; ".join(problems)))
    if held_no_thesis:
        messages.append(result("WARN", "보유 종목 thesis 누락 — 09시에 작성 필요: " + ", ".join(map(str, held_no_thesis))))
    if with_thesis and not problems:
        messages.append(result("OK", f"watchlist thesis-tracker {len(with_thesis)}종목 스키마 정상"))
    elif not with_thesis:
        messages.append(result("WARN", "watchlist thesis 미설정 — thesis-tracker 비활성(옵셔널)"))


def audit_target_consensus(data: dict[str, object], messages: list[str]) -> None:
    """보유 종목 우리 목표가 ↔ 컨센 목표주가 교차검증 (policy.consensus.target_cross_check)."""
    policy = data.get("config/policy.json") or {}
    watchlist = data.get("config/watchlist.json") or {}
    if not isinstance(policy, dict) or not isinstance(watchlist, dict):
        return
    cc = (policy.get("consensus", {}) or {}).get("target_cross_check", {})
    if not isinstance(cc, dict) or not cc.get("enabled", False):
        return
    ceiling = cc.get("ceiling_multiple", 1.15)
    cons_path = ROOT / "state" / "consensus.json"
    if not cons_path.exists():
        return
    try:
        cons = json.loads(cons_path.read_text(encoding="utf-8")).get("tickers", {})
    except Exception:  # noqa: BLE001
        return
    portfolio = data.get("config/portfolio.json") or {}
    held_tickers = {
        p.get("ticker")
        for p in (portfolio.get("positions", []) if isinstance(portfolio, dict) else [])
        if isinstance(p, dict) and (p.get("shares") or 0) > 0
    }
    over: list[str] = []
    for s in watchlist.get("stocks", []):
        if not isinstance(s, dict):
            continue
        if (s.get("shares_held") or 0) <= 0 and s.get("ticker") not in held_tickers:
            continue
        our = s.get("target_price")
        c = cons.get(s.get("ticker"), {})
        ctp = c.get("target_price")
        if not isinstance(our, (int, float)) or not isinstance(ctp, (int, float)) or ctp <= 0:
            continue
        if c.get("stale") or (c.get("baseline", {}) or {}).get("confidence") == "low":
            continue
        if our > ctp * ceiling:
            over.append(f"{s.get('ticker')} 우리 {our:,.0f} > 컨센 {ctp:,.0f}×{ceiling}")
    if over:
        messages.append(result("WARN", "목표가 컨센 상한 초과(근거 명시 또는 상한 적용 필요): " + "; ".join(over)))
    else:
        messages.append(result("OK", "보유 종목 목표가 컨센 교차검증 통과(또는 컨센 미확보)"))


def audit_estimate_alignment(data: dict[str, object], messages: list[str]) -> None:
    """보유 운용 목표가·SELL 트리거 ↔ 추정 기준선(target_estimate) 정렬 감시 (v2.24).

    진단(2026-07-20): 추정 레이어와 매매 실행 수치가 이원화된 채 괴리를 아무도 감시하지
    않았다 — 한미반도체 운용 목표 332,696 vs 추정 210,300(기대수익 -5.3%, +58% 괴리),
    신한지주 익절 트리거 110,829 > 추정 106,900(모델상 미도달 구간에 걸린 price_above).
    18시 오차 채점(watchlist 목표가)과 일요일 추정 채점(estimate_scorecard)이 각자 돌 뿐
    두 목표가 체계의 정합은 사각지대였다. 추정 수치는 낙관 편향(+10~19%p)이라 여기서는
    차단·자동 수정 없이 WARN 만 낸다(policy.reward_risk_management.holding_estimate_review).
    """
    policy = data.get("config/policy.json") or {}
    portfolio = data.get("config/portfolio.json") or {}
    if not isinstance(policy, dict) or not isinstance(portfolio, dict):
        return
    cfg = (policy.get("reward_risk_management", {}) or {}).get("holding_estimate_review", {})
    if not isinstance(cfg, dict) or not cfg.get("enabled"):
        return
    te = load_json("state/target_estimate.json")
    if not isinstance(te, dict):
        messages.append(result("INFO", "state/target_estimate.json 없음 — 추정 정렬 감시 건너뜀"))
        return
    # stale 추정으로 오탐 경보 금지 (결측 래칫 방지 — estimate_gate 동형)
    max_age = float(cfg.get("max_age_hours", 24))
    try:
        age_h = (datetime.now(KST) - datetime.fromisoformat(str(te.get("as_of", "")))).total_seconds() / 3600
    except ValueError:
        age_h = None
    if age_h is None or age_h > max_age:
        shown = f"{age_h:.1f}h" if isinstance(age_h, float) else "as_of 불명"
        messages.append(result("INFO", f"target_estimate stale({shown}>{max_age:.0f}h) — 추정 정렬 감시 보류"))
        return
    grades = set(cfg.get("allowed_grades") or ["A", "B"])
    est_map = {
        e["ticker"]: e for e in (te.get("estimates", []) or [])
        if isinstance(e, dict) and e.get("ticker") and e.get("grade") in grades
        and isinstance(e.get("estimate"), (int, float)) and e["estimate"] > 0
    }
    gap_warn = float(cfg.get("target_gap_warn_pct", 20.0))

    # ① 보유 운용 목표가 ↔ 추정 괴리 — 목표가가 (이미 낙관 편향인) 추정보다 gap_warn 이상 높으면 WARN
    gap_over: list[str] = []
    for pos in portfolio.get("positions", []):
        if not isinstance(pos, dict) or (pos.get("shares") or 0) <= 0:
            continue
        t = str(pos.get("ticker", ""))
        est = est_map.get(t)
        target = pos.get("target_price")
        if not isinstance(est, dict) or not isinstance(target, (int, float)):
            continue
        gap = (target / est["estimate"] - 1.0) * 100.0
        if gap > gap_warn:
            gap_over.append(
                f"{pos.get('name') or t} 목표 {target:,.0f} vs 추정 {est['estimate']:,.0f}"
                f"(+{gap:.0f}% 괴리, 기대수익 {est.get('expected_return_pct'):+.1f}%)"
                if isinstance(est.get("expected_return_pct"), (int, float))
                else f"{pos.get('name') or t} 목표 {target:,.0f} vs 추정 {est['estimate']:,.0f}(+{gap:.0f}% 괴리)"
            )

    # ② 추정 기준선 위 SELL price_above 트리거 — 모델대로면 영원히 안 걸리는 익절 대기주문
    trig_over: list[str] = []
    po = load_json("state/pending_orders.json")
    for o in (po.get("orders") if isinstance(po, dict) else None) or []:
        if not isinstance(o, dict) or o.get("status") != "active":
            continue
        if not str(o.get("action") or "").startswith("SELL"):
            continue
        trig = o.get("trigger") if isinstance(o.get("trigger"), dict) else {}
        val = trig.get("value")
        est = est_map.get(str(o.get("ticker", "")))
        if trig.get("type") == "price_above" and isinstance(val, (int, float)) \
                and isinstance(est, dict) and val > est["estimate"]:
            trig_over.append(
                f"{o.get('name') or o.get('ticker')} 트리거 {val:,.0f} > 추정 {est['estimate']:,.0f}"
            )

    # ③ 보유측 재검토 의무(review_required) 표면화 — 18시 §2-2 처분 누락 시 매일 반복 경보
    reviews: list[str] = []
    exit_levels = load_json("state/exit_levels.json")
    for t, v in ((exit_levels.get("tickers") if isinstance(exit_levels, dict) else None) or {}).items():
        eb = v.get("estimate") if isinstance(v, dict) else None
        if isinstance(eb, dict) and eb.get("review_required"):
            ret = eb.get("expected_return_pct")
            ret_s = f"{ret:+.1f}%" if isinstance(ret, (int, float)) else "?"
            reviews.append(f"{v.get('name') or t}(기대수익 {ret_s}·{eb.get('negative_streak')}회 연속)")

    if gap_over:
        messages.append(result(
            "WARN",
            f"운용 목표가 ↔ 추정 기준선 괴리 +{gap_warn:.0f}% 초과(목표 재산정 근거 점검 또는 §2-2 (a) 재조정 필요): "
            + "; ".join(gap_over),
        ))
    if trig_over:
        messages.append(result(
            "WARN",
            "추정 기준선 위 SELL price_above 트리거(모델상 미도달 구간 — 목표/트리거 재검토): "
            + "; ".join(trig_over),
        ))
    if reviews:
        messages.append(result(
            "WARN",
            "보유 추정 재검토 의무 발동(exit_levels estimate.review_required — 18시 §2-2 (a)/(b)/(c) 택1 처분 필요): "
            + "; ".join(reviews),
        ))
    if not (gap_over or trig_over or reviews):
        messages.append(result("OK", "보유 목표가·SELL 트리거 ↔ 추정 기준선 정렬 정상(A/B 추정 기준)"))


def audit_recovery_stage(data: dict[str, object], messages: list[str]) -> None:
    """누적 수익률 기준 회복 전략 단계 판정 (policy.weekly_recovery_plan).

    policy.weekly_recovery_plan.stages 의 각 stage 는
    `weekly_cumulative_return_pct_floor` (해당 stage 가 적용되는 누적 수익률의 하한선) 을 가진다.
    예: normal floor=-2.0 → 누적 ≥ -2.0% 이면 normal
        caution floor=-3.5 → -3.5% ≤ 누적 < -2.0% 이면 caution
        defensive floor=-5.0 → 누적 < -3.5% 이면 defensive (defensive 의 floor 는 더 하향 강등 시 사용)

    floor 가 가장 높은 stage 부터 내려가며 누적이 그 floor 이상이면 매칭.
    """
    policy = data.get("config/policy.json") or {}
    weekly = data.get("config/weekly_plan.json") or {}
    if not isinstance(policy, dict) or not isinstance(weekly, dict):
        return
    plan = policy.get("weekly_recovery_plan", {})
    if not isinstance(plan, dict):
        return
    stages = plan.get("stages", [])
    objective = weekly.get("objective", {}) if isinstance(weekly.get("objective"), dict) else {}
    starting_equity = as_number_simple(objective.get("starting_equity"))
    current_equity = as_number_simple(objective.get("current_equity"))
    if not starting_equity or not current_equity:
        messages.append(result("WARN", "recovery_stage 판정 불가 — starting/current equity 누락"))
        return
    cumulative_pct = (current_equity - starting_equity) / starting_equity * 100

    # floor 내림차순 정렬 (입력 순서 의존성 제거)
    valid_stages = [
        s for s in stages
        if isinstance(s, dict) and isinstance(s.get("weekly_cumulative_return_pct_floor"), (int, float))
    ]
    valid_stages.sort(key=lambda s: s["weekly_cumulative_return_pct_floor"], reverse=True)

    chosen = valid_stages[-1].get("stage", "defensive") if valid_stages else "normal"
    for stage in valid_stages:
        floor = stage["weekly_cumulative_return_pct_floor"]
        if cumulative_pct >= floor:
            chosen = stage.get("stage", chosen)
            break

    if chosen == "normal":
        messages.append(result("INFO", f"recovery_stage=normal (누적 {cumulative_pct:+.2f}%)"))
    else:
        messages.append(result("WARN", f"recovery_stage={chosen} (누적 {cumulative_pct:+.2f}%) — 신규 진입·비중·후보 검색 자동 축소 적용 필요"))


def as_number_simple(value: object) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    return None


def audit_market_data_tooling(messages: list[str]) -> None:
    """fetch_market_data.py·check_market_open.py·check_market_session.py 및 그 입력 설정의 무결성 확인."""
    fetch = ROOT / "scripts" / "fetch_market_data.py"
    check = ROOT / "scripts" / "check_market_open.py"
    session_check = ROOT / "scripts" / "check_market_session.py"
    score = ROOT / "scripts" / "score_candidates.py"
    allocation = ROOT / "scripts" / "compute_allocation.py"
    fundamentals_script = ROOT / "scripts" / "fetch_fundamentals.py"
    catalysts_script = ROOT / "scripts" / "fetch_catalysts.py"
    consensus_script = ROOT / "scripts" / "fetch_consensus.py"
    reconcile = ROOT / "scripts" / "reconcile_portfolio.py"
    pre_trade = ROOT / "scripts" / "pre_trade_check.py"
    trade_gate = ROOT / "scripts" / "check_trade_log_gate.py"
    lessons_idx = ROOT / "scripts" / "build_lessons_index.py"
    lessons_applied = ROOT / "scripts" / "check_lessons_applied.py"
    intraday_alerts = ROOT / "scripts" / "check_intraday_alerts.py"
    candidates = ROOT / "config" / "candidates.json"
    themes = ROOT / "config" / "themes.json"
    calendar = ROOT / "config" / "market_calendar.json"
    catalysts = ROOT / "config" / "catalysts.json"
    for path, label in [
        (fetch, "scripts/fetch_market_data.py"),
        (catalysts_script, "scripts/fetch_catalysts.py"),
        (consensus_script, "scripts/fetch_consensus.py"),
        (check, "scripts/check_market_open.py"),
        (session_check, "scripts/check_market_session.py"),
        (score, "scripts/score_candidates.py"),
        (allocation, "scripts/compute_allocation.py"),
        (fundamentals_script, "scripts/fetch_fundamentals.py"),
        (reconcile, "scripts/reconcile_portfolio.py"),
        (pre_trade, "scripts/pre_trade_check.py"),
        (trade_gate, "scripts/check_trade_log_gate.py"),
        (lessons_idx, "scripts/build_lessons_index.py"),
        (lessons_applied, "scripts/check_lessons_applied.py"),
        (intraday_alerts, "scripts/check_intraday_alerts.py"),
    ]:
        if path.exists():
            messages.append(result("OK", f"{label} present"))
        else:
            messages.append(result("FAIL", f"missing {label}"))
    if candidates.exists():
        try:
            payload = json.loads(candidates.read_text(encoding="utf-8"))
            count = len(payload.get("candidates", []))
            messages.append(result("OK", f"config/candidates.json tracks {count} candidates"))
        except Exception as exc:  # noqa: BLE001
            messages.append(result("FAIL", f"config/candidates.json parse failed: {exc}"))
    else:
        messages.append(result("WARN", "config/candidates.json missing — 신규 후보 자동 발굴 비활성"))
    if themes.exists():
        try:
            payload = json.loads(themes.read_text(encoding="utf-8"))
            count = len(payload.get("themes", []))
            messages.append(result("OK", f"config/themes.json tracks {count} themes (thematic 점수)"))
        except Exception as exc:  # noqa: BLE001
            messages.append(result("FAIL", f"config/themes.json parse failed: {exc}"))
    else:
        messages.append(result("WARN", "config/themes.json missing — thematic 점수 비활성(0.3 중립 폴백)"))
    if calendar.exists():
        try:
            payload = json.loads(calendar.read_text(encoding="utf-8"))
            year_key = f"holidays_{datetime.now(KST).year}"
            holiday_list = payload.get(year_key)
            if holiday_list is None:
                messages.append(result("WARN", f"config/market_calendar.json 에 {year_key} 없음 — 올해 휴장일 가드 무력화(연도별 갱신 필요)"))
            else:
                messages.append(result("OK", f"config/market_calendar.json lists {len(holiday_list)} holidays ({year_key})"))
        except Exception as exc:  # noqa: BLE001
            messages.append(result("FAIL", f"config/market_calendar.json parse failed: {exc}"))
    else:
        messages.append(result("WARN", "config/market_calendar.json missing — 휴장일 가드 비활성"))
    if catalysts.exists():
        try:
            payload = json.loads(catalysts.read_text(encoding="utf-8"))
            gen = payload.get("generated_events", [])
            man = payload.get("manual_events", [])
            if not isinstance(gen, list) or not isinstance(man, list):
                messages.append(result("FAIL", "config/catalysts.json: generated_events/manual_events 는 배열이어야 함"))
            else:
                today = datetime.now(KST).date().isoformat()
                stale_gen = [e for e in gen if isinstance(e, dict) and e.get("date", "") < today]
                bad = [e for e in (gen + man) if not isinstance(e, dict) or "date" not in e or "type" not in e]
                if bad:
                    messages.append(result("WARN", f"config/catalysts.json: date/type 누락 이벤트 {len(bad)}건"))
                if stale_gen:
                    messages.append(result("WARN",
                        f"config/catalysts.json: 경과한 generated 이벤트 {len(stale_gen)}건 — fetch_catalysts.py 재실행 권장"))
                messages.append(result("OK",
                    f"config/catalysts.json tracks {len(gen)} generated + {len(man)} manual catalysts"))
        except Exception as exc:  # noqa: BLE001
            messages.append(result("FAIL", f"config/catalysts.json parse failed: {exc}"))
    else:
        messages.append(result("WARN", "config/catalysts.json missing — 촉매 캘린더 비활성(옵셔널)"))
    consensus = ROOT / "state" / "consensus.json"
    if consensus.exists():
        try:
            payload = json.loads(consensus.read_text(encoding="utf-8"))
            tks = payload.get("tickers", {})
            ok = payload.get("fetched_ok", 0)
            if not isinstance(tks, dict):
                messages.append(result("FAIL", "state/consensus.json: tickers 는 객체여야 함"))
            elif ok == 0 and tks:
                messages.append(result("WARN",
                    "state/consensus.json: fetched_ok=0 — FnGuide 수집 실패(전부 stale). Phase 2 입력 점검 필요"))
            else:
                messages.append(result("OK", f"state/consensus.json: {ok}/{len(tks)} 종목 컨센 수집"))
        except Exception as exc:  # noqa: BLE001
            messages.append(result("FAIL", f"state/consensus.json parse failed: {exc}"))
    else:
        messages.append(result("WARN", "state/consensus.json missing — 컨센서스 레이어 비활성(Phase 2 입력)"))
    epreview = ROOT / "state" / "earnings_preview.json"
    espec = ROOT / "prompts" / "earnings_preview.md"
    if epreview.exists():
        try:
            payload = json.loads(epreview.read_text(encoding="utf-8"))
            act = payload.get("active", [])
            sc = payload.get("scorecard", [])
            if not isinstance(act, list) or not isinstance(sc, list):
                messages.append(result("FAIL", "state/earnings_preview.json: active/scorecard 는 배열이어야 함"))
            else:
                spec_ok = "present" if espec.exists() else "MISSING(prompts/earnings_preview.md)"
                messages.append(result("OK",
                    f"state/earnings_preview.json: active={len(act)} scored={len(sc)} (spec {spec_ok})"))
        except Exception as exc:  # noqa: BLE001
            messages.append(result("FAIL", f"state/earnings_preview.json parse failed: {exc}"))
    else:
        messages.append(result("WARN", "state/earnings_preview.json missing — earnings-preview(Phase 2) 비활성(옵셔널)"))


def audit_prompts_and_scripts(messages: list[str]) -> None:
    required_prompts = [
        "0000_global.md",
        "0630_us_close.md",
        "0900_pre_market.md",
        "1200_midday.md",
        "1500_close.md",
        "1800_report.md",
        "saturday_review.md",
        "sunday_strategy.md",
        "sunday_archive.md",
        "sunday_policy_review.md",
        "weekend_report.md",
    ]
    for name in required_prompts:
        path = ROOT / "prompts" / name
        if not path.exists():
            messages.append(result("FAIL", f"missing prompt: prompts/{name}"))
            continue
        text = path.read_text(encoding="utf-8")
        if name != "weekend_report.md" and "weekly_plan.json" not in text:
            messages.append(result("WARN", f"prompts/{name} does not reference weekly_plan.json"))
        else:
            messages.append(result("OK", f"prompts/{name} present"))

    run_prompt = (ROOT / "scripts" / "run_prompt.ps1").read_text(encoding="utf-8")
    if "C:\\Users\\zzxx7" in run_prompt:
        messages.append(result("FAIL", "run_prompt.ps1 still contains old hard-coded user path"))
    elif "saturday_review" in run_prompt and "sunday_strategy" in run_prompt and "0000_global" in run_prompt:
        messages.append(result("OK", "run_prompt.ps1 supports 00:30 and split weekend prompts"))
    else:
        messages.append(result("WARN", "run_prompt.ps1 may not support all prompt slots"))

    register = (ROOT / "scripts" / "register_tasks.ps1").read_text(encoding="utf-8")
    if "C:\\Users\\zzxx7" in register:
        messages.append(result("FAIL", "register_tasks.ps1 still contains old hard-coded user path"))
    elif "saturday_review" in register and "sunday_strategy" in register and "0000_global" in register:
        messages.append(result("OK", "register_tasks.ps1 supports 00:30 and split weekend schedules"))
    else:
        messages.append(result("WARN", "register_tasks.ps1 may not schedule all slots"))


# '한눈에 보기'(카톡 발송부)에 노출되면 안 되는 운영 용어 — 리포트 가독성 원칙 §3 의 기계 점검.
# 행동을 바꾼 요인은 사람 말로 녹여 쓰는 것이 규칙이며, 게이트/내부 지표 명칭 노출은 WARN.
# 계약 단일 스펙: docs/report_contract.md §3 (본문 전체의 고정밀 검사는 check_report_contract.py).
GLANCE_BANNED_TOKENS = [
    "live_verify", "web_verify", "pre_trade", "resync", "HTTP 403",
    "freshness", "snapshot_age", "tier=", "stale", "mark-to-market", "time_stop", "§",
]


def _holidays_map() -> dict[str, str]:
    """market_calendar.json 의 holidays_<YYYY> 연도 키를 전부 병합해 {date: name} 으로 반환.
    (기존 버그 수정: 'holidays' 라는 존재하지 않는 키를 읽어 공휴일 판정이 항상 무력화돼 있었다.)"""
    try:
        calendar = read_json(ROOT / "config" / "market_calendar.json")
    except (OSError, json.JSONDecodeError):
        return {}
    if not isinstance(calendar, dict):
        return {}
    merged: dict[str, str] = {}
    for key, value in calendar.items():
        if isinstance(key, str) and key.startswith("holidays_") and isinstance(value, list):
            for h in value:
                if isinstance(h, dict) and h.get("date"):
                    merged[str(h["date"])] = str(h.get("name", "공휴일"))
                elif isinstance(h, str):
                    merged[h] = "공휴일"
    return merged


def is_business_day(target) -> bool:
    """주말 + market_calendar.json 휴장일 판정 (의존성 0 유지 — check_market_open 로직 축약)."""
    if target.weekday() >= 5:
        return False
    return target.isoformat() not in _holidays_map()


def is_business_day_today() -> bool:
    return is_business_day(datetime.now(KST).date())


# 무체결 날에도 EOD_MARK 1줄 의무(2026-07-06 발효) — '체결 없음'과 '기록 없음' 구분.
# 근거: reports/2026-07-05-pipeline-counterfactual-research.md 안건⑨ — 6/26·6/29·7/1·7/3 에
# OPEN_CHECK/EOD_MARK 부재로 반사실 검증·reconcile 이 '기록 없음'을 해석해야 했다.
TRADE_LOG_DAILY_MARK_SINCE = "2026-07-06"


def audit_trade_log_daily_mark(messages: list[str]) -> None:
    """영업일별 trade_log 엔트리 존재 점검 — 발효일 이후 영업일에 ts 일자 엔트리가 0건이면 WARN."""
    path = ROOT / "state" / "trade_log.jsonl"
    if not path.exists():
        return  # 부재 자체는 audit_trade_log 가 이미 WARN
    logged_dates: set[str] = set()
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            try:
                ts = str(json.loads(line).get("ts", ""))
            except json.JSONDecodeError:
                continue
            if len(ts) >= 10:
                logged_dates.add(ts[:10])
    except OSError:
        return
    now = datetime.now(KST)
    since = max(
        datetime.fromisoformat(TRADE_LOG_DAILY_MARK_SINCE).date(),
        (now - timedelta(days=7)).date(),  # 검사창 상한 7일 — 과거 소급 경보 방지
    )
    missing: list[str] = []
    day = since
    while day <= now.date():
        # 당일은 18:30(EOD_MARK 기록 시한) 이후에만 검사 — 장중 audit 오탐 방지
        if day == now.date() and now.time() < dt_time(18, 30):
            break
        if is_business_day(day) and day.isoformat() not in logged_dates:
            missing.append(day.isoformat())
        day += timedelta(days=1)
    if missing:
        messages.append(result(
            "WARN",
            "trade_log 영업일 기록 공백(무체결 날도 EOD_MARK 1줄 의무 — 2026-07-06 발효): " + ", ".join(missing),
        ))
    else:
        messages.append(result("OK", "trade_log 영업일 기록 계약 충족(발효일 이후 공백 없음)"))


def extract_glance_block(text: str) -> str:
    """'### 한눈에 보기' 섹션 본문만 추출 (다음 ###/## 헤더 전까지)."""
    m = re.search(r"^###\s*한눈에 보기.*?$", text, re.MULTILINE)
    if not m:
        return ""
    rest = text[m.end():]
    nxt = re.search(r"^#{2,3}\s", rest, re.MULTILINE)
    return rest[: nxt.start()] if nxt else rest


def audit_reports(messages: list[str]) -> None:
    all_reports = sorted((ROOT / "reports").glob("*.md"))
    # 시간대별 분리 파일(YYYY-MM-DD-{00,06,09,12,15,18}.md) 및 구버전 단일 파일(YYYY-MM-DD.md) 모두 인식
    reports = [
        path for path in all_reports
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}(?:-(?:00|06|09|12|15|18))?\.md", path.name)
    ]
    if not reports:
        messages.append(result("WARN", "no daily reports found"))
        return
    # 시간대별 분리 파일이 있으면 그것 우선 검사
    latest = reports[-1]
    text = latest.read_text(encoding="utf-8")
    messages.append(result("INFO", f"latest daily report: {latest.name}"))
    # 구버전 단일 파일에만 자리표시자가 존재
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}\.md", latest.name) and "(아래는" in text:
        messages.append(result("WARN", f"{latest.name} still has routine placeholders"))
    if not re.search(r"본 산출물은 학습|실제 투자", text):
        messages.append(result("WARN", f"{latest.name} may be missing disclaimer language"))

    # ---- 오늘자 파일 한정 점검 (과거 리포트는 불변 히스토리 — 소급 경고 금지) ----
    today_str = datetime.now(KST).date().isoformat()
    today_files = [p for p in reports if p.name.startswith(today_str)]

    # (1) 00시 슬롯 누락 — 월요일 00시 routine 미발화가 3주 연속 관측됨(2026-05-25·06-01·06-08).
    #     등록은 레포 밖(claude.ai routines)이라 여기서는 표면화만 한다.
    if is_business_day_today() and today_files and not (ROOT / "reports" / f"{today_str}-00.md").exists():
        messages.append(result(
            "WARN",
            f"reports/{today_str}-00.md 누락 — 00시(자정 글로벌) routine 등록/실행 확인 필요",
        ))

    # (2) 카톡 발송부('한눈에 보기') 운영 용어 노출 점검 — 오늘 생성분만.
    leaked: list[str] = []
    for p in today_files:
        glance = extract_glance_block(p.read_text(encoding="utf-8"))
        if not glance:
            continue
        tokens = sorted({tok for tok in GLANCE_BANNED_TOKENS if tok in glance})
        if tokens:
            leaked.append(f"{p.name}({', '.join(tokens)})")
    if leaked:
        messages.append(result(
            "WARN",
            "리포트 '한눈에 보기'에 운영 용어 노출(가독성 원칙 §3 — 사람 말로 풀어쓸 것): " + "; ".join(leaked),
        ))


SLOT_MATRIX_06_SINCE = "2026-07-02"  # 06시 슬롯 신설일 — 이전 날짜는 06 부재를 따지지 않는다. 발화 요일은 화~토(미국 세션 다음날 아침)


def audit_slot_matrix(messages: list[str]) -> None:
    """지난 7일(어제~D-7) 슬롯·주말 산출물 발화 매트릭스 (plan_hourly_report_gap_fix Phase 1-1).

    기존 감사는 '당일 00시 부재' 1종만 봐서 주간 아카이브 3주 사망(W24~W26)·주말 루틴 미발화를
    아무도 감지하지 못했다. 여기서는 완결된 날짜(어제까지)만 검사해 장중 push 오탐을 피한다.
    관측 전용 — WARN/INFO 만 내고 FAIL 은 내지 않는다(빌드 차단 금지).
    """
    reports_dir = ROOT / "reports"
    today = datetime.now(KST).date()
    holidays = _holidays_map()
    missing_days: list[str] = []
    missing_06: list[str] = []
    for back in range(1, 8):
        d = today - timedelta(days=back)
        ds = d.isoformat()
        missing: list[str] = []
        wd = d.weekday()
        if wd < 5:  # 평일
            if ds in holidays:
                # 휴장 평일: 00(무가드)·09(축약 의무 생성)·18(축약 모드)은 기대, 12/15는 프롬프트가 생략 허용
                expected = ("00", "09", "18")
            else:
                expected = ("00", "09", "12", "15", "18")
            for hh in expected:
                if not (reports_dir / f"{ds}-{hh}.md").exists():
                    missing.append(f"{hh}시")
            if not (reports_dir / f"{ds}-audit.md").exists():
                missing.append("audit")
            # 06시 슬롯은 "미국장 마감 확정" 리포트 — 직전 밤 미국 세션(월~금 ET)이 있는
            # 화~토 아침에만 발화한다(등록 cron 화~토, 2026-07-20 운영 확정). 월요일은 직전
            # 미국 세션이 없어 발화 대상이 아니다 — 월~금 전제로 매주 월요일을 오탐하던 검사 정정.
            if wd >= 1 and ds >= SLOT_MATRIX_06_SINCE and not (reports_dir / f"{ds}-06.md").exists():
                missing_06.append(ds)
        elif wd == 5:  # 토요일 — 00시(매일 발화) + 06시(금요일 미국 세션 마감) + 사후분석
            if not (reports_dir / f"{ds}-00.md").exists():
                missing.append("00시")
            if ds >= SLOT_MATRIX_06_SINCE and not (reports_dir / f"{ds}-06.md").exists():
                missing_06.append(ds)
            if not (reports_dir / f"{ds}-saturday-review.md").exists():
                missing.append("saturday-review")
        else:  # 일요일 — 00시 + 전략 + 정책리뷰 + 주간 아카이브(그 주 ISO 주차)
            if not (reports_dir / f"{ds}-00.md").exists():
                missing.append("00시")
            if not (reports_dir / f"{ds}-sunday-strategy.md").exists():
                missing.append("sunday-strategy")
            if not (reports_dir / f"{ds}-policy-review.md").exists():
                missing.append("policy-review")
            iso = d.isocalendar()
            archive_name = f"{iso[0]}-W{iso[1]:02d}-archive.md"
            if not (reports_dir / archive_name).exists():
                missing.append(f"주간아카이브({archive_name})")
        if missing:
            missing_days.append(f"{ds}: {', '.join(missing)}")
    if missing_days:
        messages.append(result(
            "WARN",
            "슬롯 산출물 누락(지난 7일): " + "; ".join(missing_days)
            + " — 루틴 미발화 의심, claude.ai/code/routines 등록 상태 확인",
        ))
    else:
        messages.append(result("OK", "지난 7일 슬롯·주말 산출물 매트릭스 결손 없음"))
    if missing_06:
        messages.append(result("WARN", "06시 리포트 부재(발화 요일 화~토 기준): " + ", ".join(missing_06)))

    # 주간 아카이브 상시 점검 — 7일 창 밖으로 밀려나면 영구 실종 처리되던 사각지대 보강.
    # W24~W26 3주 연속 사망을 이 함수가 존재하고도 W27 하나만 반복 경고하던 실사례(2026-07-08).
    sundays = [today - timedelta(days=back) for back in range(1, 36)
               if (today - timedelta(days=back)).weekday() == 6][:5]
    missing_archives = []
    fallback_archives = []  # P2 B-2 (v2.33) — 기계 폴백 인덱스는 '있음'이되 루틴 미발화 신호는 유지
    for d in sundays:
        iso = d.isocalendar()
        archive_name = f"{iso[0]}-W{iso[1]:02d}-archive.md"
        archive_path = reports_dir / archive_name
        if not archive_path.exists():
            missing_archives.append(f"{archive_name}(일요일 {d.isoformat()})")
        else:
            try:
                head = archive_path.read_text(encoding="utf-8", errors="ignore")[:400]
            except OSError:
                head = ""
            if "fallback-index" in head:
                fallback_archives.append(archive_name)
    if missing_archives:
        messages.append(result(
            "WARN",
            "주간 아카이브 누락(최근 5주 상시 점검): " + ", ".join(missing_archives)
            + " — 소급 생성 또는 일 21시 아카이브 루틴 등록 상태 확인",
        ))
    if fallback_archives:
        messages.append(result(
            "WARN",
            "주간 아카이브가 기계 폴백 인덱스로 대체됨(LLM 응축 아님): " + ", ".join(fallback_archives)
            + " — 일 21시 아카이브 루틴 미발화 신호. claude.ai/code/routines 등록 상태 확인. "
            "다음 일요일 루틴이 정상 발화하면 폴백 파일을 정식 응축으로 덮어써도 된다",
        ))


def audit_state_schema(messages: list[str]) -> None:
    """LLM 이 손으로 쓰는 state 파일의 스키마 검증 (plan_hourly_report_gap_fix Phase 1-5).

    check_state_schema.py 를 subprocess 로 실행(체크 자체는 의존성 0 유지)해 위반을 WARN 으로 흡수.
    형식이 어긋난 예측은 채점 스크립트가 조용히 스킵하는 무음 실패가 되므로 표면화가 목적이다.
    """
    script = ROOT / "scripts" / "check_state_schema.py"
    if not script.exists():
        messages.append(result("WARN", "scripts/check_state_schema.py missing — state 스키마 게이트 비활성"))
        return
    try:
        proc = subprocess.run(
            [sys.executable, str(script)], capture_output=True, text=True, timeout=30, cwd=str(ROOT),
        )
        payload = json.loads(proc.stdout or "{}")
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError) as exc:
        messages.append(result("WARN", f"state 스키마 검사 실행 실패: {exc}"))
        return
    violations = payload.get("violations", [])
    if violations:
        detail = "; ".join(str(v) for v in violations[:6])
        more = f" 외 {len(violations) - 6}건" if len(violations) > 6 else ""
        messages.append(result("WARN", f"state 스키마 위반(채점 누락 위험): {detail}{more}"))
    else:
        messages.append(result("OK", "state 스키마 정상 (inference_log·pending_orders·weekly_plan)"))


def audit_report_contract(messages: list[str]) -> None:
    """당일 슬롯 리포트의 형식 계약 검사 (plan Phase 1-4 — 단일 스펙 docs/report_contract.md).

    파서 앵커(슬롯 헤더·한눈에 보기·시리즈 줄) 위반이 "카톡이 안 오는" 형태로만
    사후 발견되던 것을 발행 당일 WARN 으로 표면화한다. 관측 전용 — FAIL 없음.
    """
    script = ROOT / "scripts" / "check_report_contract.py"
    if not script.exists():
        messages.append(result("WARN", "scripts/check_report_contract.py missing — 리포트 계약 검사 비활성"))
        return
    try:
        proc = subprocess.run(
            [sys.executable, str(script)], capture_output=True, text=True, timeout=30, cwd=str(ROOT),
        )
        payload = json.loads(proc.stdout or "{}")
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError) as exc:
        messages.append(result("WARN", f"리포트 계약 검사 실행 실패: {exc}"))
        return
    checked = payload.get("files_checked", 0)
    if not checked:
        messages.append(result("INFO", "오늘 슬롯 리포트 없음 — 계약 검사 대상 없음"))
        return
    violations = payload.get("violations", [])
    if violations:
        detail = "; ".join(
            f"{v.get('file')}({v.get('rule')}: {str(v.get('detail'))[:60]})" for v in violations[:6]
        )
        more = f" 외 {len(violations) - 6}건" if len(violations) > 6 else ""
        messages.append(result("WARN", f"리포트 계약 위반: {detail}{more}"))
    else:
        messages.append(result("OK", f"오늘 슬롯 리포트 {checked}건 계약 검사 통과"))


# 핫패스 파일 크기 상한 — 초과 시 콘텍스트 오버 위험 (docs/plan_context_compaction.md 진단 근거).
CONTEXT_BUDGET = {
    "config/watchlist.json": {"max_bytes": 100_000, "max_lines": 1_500},
    "config/policy.json": {"max_bytes": 95_000},
    "config/weekly_plan.json": {"max_bytes": 35_000},
    "state/lessons.md": {"max_bytes": 60_000},
    "state/inference_checklist.md": {"max_bytes": 4_000, "max_lines": 40},
}
PROMPT_INFO_BYTES = 35_000   # 참고 표시(성장 추적)
PROMPT_WARN_BYTES = 60_000   # 경고 — 프롬프트 감량 필요

# --- P2 F·G (v2.33, docs/plan_removal_exclusion.md §5-F·G — 2026-08-13 사용자 승인) ---
# F: 같은 항목이 CONTEXT_ESCALATE_DAYS 이상 연속 예산 초과면 WARN → FAIL 승격.
#    WARN 만성화(경보 피로)가 5개 파일 동시 초과 방치의 직접 원인이었다(§2-A 실측).
#    14일 ≈ 10영업일 — schema_gate 의 '10영업일 연속' strict 승격 기준과 대칭.
#    FAIL 은 리포트·카톡 발송 후 런만 빨갛게 만든다(pipeline_audit 의 품질/전송 분리 구조).
# G: 프롬프트 크기의 7일 전 대비 순증을 추적 — 절대 상한만으론 재비대를 못 잡는다
#    (0900 실측: 6/12 수동 감량 후 +37% 재비대).
CONTEXT_STATE = ROOT / "state" / "context_budget_state.json"
CONTEXT_ESCALATE_DAYS = 14        # 연속 초과 일수(달력) — 이상이면 FAIL
CONTEXT_STREAK_GAP_DAYS = 3       # 감사 미실행 공백 허용 — 초과 시 새 streak 으로 리셋
PROMPT_GROWTH_INFO_BYTES = 1_024  # 7일 전 대비 이 이상 커지면 INFO
PROMPT_SIZES_KEEP = 35            # 크기 스냅샷 보존 일수 (자체 보존창 — P1 원칙)


def audit_context_budget(data: dict[str, object], messages: list[str]) -> None:
    """매 routine 이 의무 적재하는 핫패스 파일의 크기 래칫 감시.

    매매 룰 래칫(blocked_day_rate)과 동형의 '콘텍스트 래칫' 안전장치 — 무한 누적 필드가
    다시 자라면 compact_state.py 실행(또는 정책 검토)을 촉구한다.
    v2.33 F: 만성 초과(14일+ 연속)는 FAIL 로 승격한다. streak 은
    state/context_budget_state.json 에 영속(pipeline_audit 워크플로가 커밋).
    """
    over_items: list[tuple[str, str]] = []  # (안정 키, 표시 문자열)
    for rel, limits in CONTEXT_BUDGET.items():
        path = ROOT / rel
        if not path.exists():
            continue
        size = path.stat().st_size
        if size > limits.get("max_bytes", float("inf")):
            over_items.append((rel, f"{rel} {size:,}B>{limits['max_bytes']:,}B"))
            continue
        max_lines = limits.get("max_lines")
        if max_lines:
            n_lines = path.read_text(encoding="utf-8").count("\n") + 1
            if n_lines > max_lines:
                over_items.append((rel, f"{rel} {n_lines:,}줄>{max_lines:,}줄"))

    weekly = data.get("config/weekly_plan.json")
    if isinstance(weekly, dict) and len(weekly.get("watch_items") or []) > 20:
        over_items.append(("weekly_plan.watch_items", f"weekly_plan.watch_items {len(weekly['watch_items'])}개>20개"))
    portfolio = data.get("config/portfolio.json")
    if isinstance(portfolio, dict) and len(portfolio.get("history") or []) > 20:
        over_items.append(("portfolio.history", f"portfolio.history {len(portfolio['history'])}건>20건"))

    # streak 영속화 — 같은 날짜 중복 실행(감사 2경로: pipeline_audit + build_and_notify)은
    # last 만 갱신되므로 멱등. 예산 내로 복귀한 항목은 streak 을 지운다(해소).
    try:
        state = json.loads(CONTEXT_STATE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        state = {}
    streaks: dict = state.setdefault("streaks", {})
    today = datetime.now(KST).date()
    today_s = today.isoformat()
    over_keys = {k for k, _ in over_items}
    for key in [k for k in streaks if k not in over_keys]:
        del streaks[key]
    warn_labels: list[str] = []
    fail_labels: list[str] = []
    for key, disp in over_items:
        cur = streaks.get(key)
        if isinstance(cur, dict):
            try:
                gap = (today - datetime.fromisoformat(cur["last"]).date()).days
            except (KeyError, ValueError):
                gap = None
            if gap is None or gap > CONTEXT_STREAK_GAP_DAYS:
                cur = None
        if not isinstance(cur, dict):
            cur = {"since": today_s}
        cur["last"] = today_s
        streaks[key] = cur
        days = (today - datetime.fromisoformat(cur["since"]).date()).days + 1
        label = f"{disp} (연속 {days}일째)"
        (fail_labels if days >= CONTEXT_ESCALATE_DAYS else warn_labels).append(label)

    prescription = (
        " — 처방: watchlist/watch_items/history/lessons(항목 7일 창·카운터 체인)는 compact_state.py "
        "자동 이관(lessons 가 남으면 weekly_compact.yml 실행 여부 확인), policy.json 은 "
        "유래·사례 산문의 docs/policy_rationale.md 이관(v2.33 관례 — 신규 룰은 본문에 "
        "룰·파라미터·ref 만)"
    )
    if fail_labels:
        messages.append(result(
            "FAIL",
            "콘텍스트 예산 만성 초과(v2.33 F — 연속 "
            f"{CONTEXT_ESCALATE_DAYS}일+ 로 WARN 승격): " + "; ".join(fail_labels)
            + prescription
            + ". 감량이 불가능하면 임계 재조정을 sunday_policy_review 정식 패치(근거 명기)로 결정한다"
            " — 만성 WARN 방치가 이 승격의 도입 사유다",
        ))
    if warn_labels:
        messages.append(result("WARN", "핫패스 콘텍스트 예산 초과: " + "; ".join(warn_labels) + prescription))
    if not fail_labels and not warn_labels:
        messages.append(result("OK", "핫패스 콘텍스트 예산(watchlist/policy/weekly_plan/lessons/history) 정상"))

    # P1 C-4 (v2.32, docs/plan_removal_exclusion.md §5-C) — glossary 용어 수 감시.
    # 설계상 append-only(재정의 금지·신규 1줄 등재)라 유일하게 캡이 없던 지식 파일.
    # 자동 이관은 없음(어떤 용어가 기초 용어인지는 LLM 판단) — 측정·경보만.
    glossary = ROOT / "state" / "glossary.md"
    if glossary.exists():
        n_terms = sum(1 for l in glossary.read_text(encoding="utf-8").splitlines()
                      if l.lstrip().startswith("- **"))
        if n_terms > 200:
            messages.append(result("WARN", f"glossary 용어 {n_terms}개 > 캡 200 — 사용 빈도 하위 용어의 "
                                           "archive 이관을 sunday_policy_review 에 상정"))
        elif n_terms > 180:
            messages.append(result("INFO", f"glossary 용어 {n_terms}개 (캡 200 접근 — 성장 추적)"))

    heavy = []
    prompt_sizes: dict[str, int] = {}
    for p in sorted((ROOT / "prompts").glob("*.md")):
        size = p.stat().st_size
        prompt_sizes[p.name] = size
        if size > PROMPT_WARN_BYTES:
            messages.append(result("WARN", f"프롬프트 감량 필요: prompts/{p.name} {size:,}B (상한 {PROMPT_WARN_BYTES:,}B)"))
        elif size > PROMPT_INFO_BYTES:
            heavy.append(f"{p.name} {size:,}B")
    if heavy:
        messages.append(result("INFO", "프롬프트 크기 추적: " + ", ".join(heavy) + f" (참고 기준 {PROMPT_INFO_BYTES:,}B)"))

    # P2 G (v2.33) — 프롬프트 순증 추적: 7일+ 전 스냅샷 대비 PROMPT_GROWTH_INFO_BYTES 이상
    # 커진 프롬프트를 INFO 로 표면화. sunday_policy_review §3 의 순증 금지 관례(추가 시 은퇴
    # 명시)가 지켜지는지의 기계 지표다.
    hist: list = state.setdefault("prompt_sizes", [])
    if hist and hist[-1].get("date") == today_s:
        hist[-1]["sizes"] = prompt_sizes
    else:
        hist.append({"date": today_s, "sizes": prompt_sizes})
    del hist[:-PROMPT_SIZES_KEEP]
    baseline = next((e for e in reversed(hist)
                     if (today - datetime.fromisoformat(e["date"]).date()).days >= 7), None)
    if baseline:
        grown = []
        for name, size in prompt_sizes.items():
            delta = size - int(baseline["sizes"].get(name, size))
            if delta >= PROMPT_GROWTH_INFO_BYTES:
                grown.append(f"{name} +{delta:,}B")
        if grown:
            messages.append(result(
                "INFO",
                f"프롬프트 순증({baseline['date']} 대비): " + "; ".join(grown)
                + " — 순증 금지 관례(§3, 추가 시 기존 문구 은퇴 명시) 준수 점검",
            ))
    try:
        CONTEXT_STATE.write_text(json.dumps(state, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    except OSError:
        pass  # 상태 저장 실패가 감사 자체를 막지 않는다 (다음 실행에서 streak 재시작)


def audit_inference_loop(messages: list[str]) -> None:
    """선제적 추론 루프(proactive_inference) 가동·채점 무결성 감시 (Phase 2).

    체크리스트 크기 래칫은 audit_context_budget 가 담당하고, 여기서는
    ①루프 가동(예측 적재) 여부 ②미채점 누적 ③high-confidence 적중률을 표면화한다.
    Phase 1(관측 시작 직후)의 0건은 정상 — INFO 로만 알린다(오탐 방지).
    """
    pol = load_json("config/policy.json")
    pi = (pol or {}).get("proactive_inference") if isinstance(pol, dict) else None
    if not isinstance(pi, dict) or not pi.get("enabled"):
        return  # 루프 비활성 — 감시 대상 아님

    log = ROOT / "state" / "inference_log.jsonl"
    n_pred = 0
    if log.exists():
        for line in log.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not rec.get("_meta") and "prediction" in rec:
                n_pred += 1

    sc = load_json("state/inference_scorecard.json")
    scoring = (sc or {}).get("scoring") if isinstance(sc, dict) else None
    if n_pred == 0:
        messages.append(result("INFO", f"선제 추론 루프 Phase {pi.get('phase', '?')} — 예측 적재 대기(원장 0건, 다음 routine 부터 누적)"))
    elif isinstance(scoring, dict):
        n_scored = scoring.get("n_scored", 0)
        unscored = n_pred - n_scored
        if unscored >= 5:
            messages.append(result("WARN", f"선제 추론 미채점 누적 {unscored}건(예측 {n_pred}/채점 {n_scored}) — 18시·09시 채점 단계 점검"))
        else:
            messages.append(result("OK", f"선제 추론 루프 가동 — 예측 {n_pred}건/채점 {n_scored}건"))
        # high-confidence 적중률 — 공격(Tier2) 개방 자격 신호
        hi = (scoring.get("by_confidence_band") or {}).get("high")
        if isinstance(hi, dict) and not hi.get("status") and hi.get("hit_rate") is not None:
            hr = hi["hit_rate"]
            if hr < 0.5:
                messages.append(result("INFO", f"high-confidence 적중률 {hr:.0%}(<50%) — Tier2 공격 개방 보류 권고(action_ladder)"))
    else:
        messages.append(result("OK", f"선제 추론 루프 가동 — 예측 {n_pred}건"))


def audit_github_notify(messages: list[str]) -> None:
    # 2026-12-13 카톡 알림 제거(사용자 요청) — 발송 트리거·원장 대사·토큰 만료 경보를 더 하지 않는다.
    # 리포트 확인 경로는 Pages 와 Claude 듀엣 채팅. 아래 코드는 복원 시 참고용으로 남긴다.
    messages.append(result("INFO", "카톡 알림 제거됨(2026-12-13) — 발송 대사 생략"))
    return
    workflow = ROOT / ".github" / "workflows" / "build_and_notify.yml"
    sender = ROOT / "scripts" / "send_kakao.py"
    if not workflow.exists():
        messages.append(result("FAIL", "GitHub workflow missing"))
        return
    w_text = workflow.read_text(encoding="utf-8")
    s_text = sender.read_text(encoding="utf-8") if sender.exists() else ""
    required = ["weekly:", "weekly-archive:", "audit:", "sat-review:", "sun-strategy:", "policy-review:"]
    missing = [prefix for prefix in required if prefix not in w_text or prefix not in s_text]
    if not missing:
        messages.append(result("OK", "audit and weekend report commits trigger Kakao notification"))
    else:
        messages.append(result("WARN", "notification triggers incomplete: " + ", ".join(missing)))

    # ---- 발송 이력 원장 대사 (plan Phase 1-3) — 설정 grep 이 아니라 실제 발송 기록을 본다 ----
    ledger_path = ROOT / "state" / "notify_log.jsonl"
    if not ledger_path.exists():
        messages.append(result("INFO", "notify_log 원장 없음(시행 초기) — 다음 발송부터 기록·대사"))
        return
    entries: list[dict] = []
    for raw in ledger_path.read_text(encoding="utf-8").splitlines():
        try:
            e = json.loads(raw)
        except json.JSONDecodeError:
            continue
        if isinstance(e, dict):
            entries.append(e)
    if not entries:
        messages.append(result("INFO", "notify_log 원장 비어 있음(시행 초기)"))
        return
    dates = sorted({str(e.get("ts", ""))[:10] for e in entries if e.get("ts")})
    first_day = dates[0] if dates else ""
    yesterday = (datetime.now(KST).date() - timedelta(days=1)).isoformat()
    y_entries = [e for e in entries if str(e.get("ts", "")).startswith(yesterday)]
    fails = [e for e in y_entries if e.get("event") == "send" and not e.get("ok")]
    if fails:
        detail = "; ".join(f"{e.get('slot', '?')}: {str(e.get('reason', ''))[:60]}" for e in fails[:4])
        messages.append(result("WARN", f"카카오 발송 실패 기록(어제): {detail}"))
    if first_day and first_day <= yesterday:
        sent_slots = {str(e.get("slot")) for e in y_entries if e.get("event") == "send" and e.get("ok")}
        unsent = [
            f"{hh}시" for hh in ("00", "06", "09", "12", "15", "18")
            if (ROOT / "reports" / f"{yesterday}-{hh}.md").exists() and hh not in sent_slots
        ]
        if unsent:
            messages.append(result(
                "WARN",
                f"발송 성공 기록 없음(어제 {yesterday}): {', '.join(unsent)} — 리포트는 있으나 카톡 미발송/규약 불일치 의심",
            ))
        elif not fails:
            messages.append(result("OK", "어제 슬롯 발송 원장 대사 일치"))
    # 토큰 만료 경보 v2 (2026-07-08) — 카카오는 만료 30일 전부터 "매 갱신 호출마다" 새 토큰을
    # 반환하므로 token_refresh 가 매일 찍혀 구버전 "마지막 로테이션 53일 경과" 조건은 영원히
    # 미충족이었다(구조적 무경보). 새 판정: 최근 token_refresh 신호가 살아 있으면 사용 중인
    # Secret 이 만료 30일 창 안이라는 뜻 — 같은 token_sha 의 첫 신호일 기준으로 잔여일을 추정한다.
    refresh_events = [e for e in entries if e.get("event") == "token_refresh"]
    if refresh_events:
        def _day(e: dict) -> str:
            return str(e.get("ts", ""))[:10]
        last_e = max(refresh_events, key=_day)
        try:
            age_since_last = (datetime.now(KST).date() - datetime.strptime(_day(last_e), "%Y-%m-%d").date()).days
        except ValueError:
            age_since_last = 999
        if age_since_last <= 3:  # 신호가 계속 오는 중 = Secret 미교체 상태로 만료 창 진행 중
            sha = last_e.get("token_sha")
            window = [_day(e) for e in refresh_events if sha is None or e.get("token_sha") == sha]
            first = min(window)
            try:
                elapsed = (datetime.now(KST).date() - datetime.strptime(first, "%Y-%m-%d").date()).days
            except ValueError:
                elapsed = 0
            days_left = max(0, 30 - elapsed)
            level = "FAIL" if days_left <= 7 else "WARN"
            messages.append(result(
                level,
                f"카카오 refresh_token 만료 창 진행 중 — 첫 로테이션 신호 {first}, 잔여 약 {days_left}일. "
                "Secret(KAKAO_REFRESH_TOKEN) 을 카톡으로 전달된 새 토큰으로 교체 필요",
            ))


def audit_lessons_applied(messages: list[str]) -> None:
    """check_lessons_applied.py 를 실행 — lessons.md 의 자기-인지 미반영 교훈(명문화 필요·미적용 등 +
    반복 마커)이 policy/prompts 에 실제 반영됐는지 대조한다(v2.5).

    hard 미반영은 WARN 으로 표면화(자기보완 루프가 교훈을 드롭하던 갭을 매 감사에서 노출).
    하드 차단(FAIL)을 원하면 워크플로우에서 LESSONS_ENFORCE=1 로 이 스크립트를 별도 게이트로 돌린다.
    """
    script = ROOT / "scripts" / "check_lessons_applied.py"
    if not script.exists():
        messages.append(result("WARN", "scripts/check_lessons_applied.py 없음 — 교훈 반영 점검 비활성"))
        return
    proc = subprocess.run([sys.executable, str(script)], capture_output=True, text=True)
    payload_path = ROOT / "state" / "lessons_applied.json"
    try:
        payload = json.loads(payload_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        messages.append(result("WARN", "lessons_applied.json 파싱 실패 — 교훈 반영 점검 건너뜀"))
        return
    hard = payload.get("open_items_hard", [])
    soft = payload.get("open_items_soft", [])
    manual = payload.get("open_items_manual", [])
    if hard:
        for it in hard[:3]:
            messages.append(result("WARN", f"교훈 미반영(반복): {it.get('section')} — policy/prompt 에 강제 필요"))
        if len(hard) > 3:
            messages.append(result("WARN", f"교훈 미반영(반복) 외 {len(hard) - 3}건 더 — state/lessons_applied.json 참조"))
    elif soft:
        messages.append(result("INFO", f"교훈 미반영(단발) {len(soft)}건 — sunday_policy_review 에서 검토"))
    else:
        messages.append(result("OK", "lessons.md 자기-인지 미반영(반복/단발) 교훈 없음"))
    if manual:
        messages.append(result("INFO", f"교훈 수동검토 {len(manual)}건(자동 검증 불가 앵커 부재) — sunday_policy_review 확인"))
    # P1 C-1 (v2.32, docs/plan_removal_exclusion.md §5-C) — 차단·상한 류 신규 룰의 expiry 미표기.
    # warn 모드: 등록을 촉구만 한다. 일몰 제도(lessons_rule_sunset v2.11)에 대상을 공급하는 입구 게이트.
    sunset_missing = payload.get("sunset_unregistered", [])
    if sunset_missing:
        heads = "; ".join(f"{it.get('section')}" for it in sunset_missing[:3])
        messages.append(result(
            "WARN",
            f"일몰 미등록 룰 {len(sunset_missing)}건 — 차단·상한 류 '다음 적용 룰'에 "
            f"(expiry: YYYY-MM-DD) 표기 필요(기본 5거래일, policy.lessons_rule_sunset): {heads}",
        ))


def audit_trade_provenance(messages: list[str]) -> None:
    """check_trade_log_gate.py 를 subprocess 로 실행 — price_source 누락(묵은/미검증) + 장중 시간 밖 booking 을 FAIL 로 차단.

    위반이 있으면 [FAIL] 을 남겨 audit_pipeline 이 exit 1 → build_and_notify 빌드 실패로 가시화한다.
    """
    script = ROOT / "scripts" / "check_trade_log_gate.py"
    if not script.exists():
        messages.append(result("WARN", "scripts/check_trade_log_gate.py 없음 — trade log 게이트 비활성"))
        return
    proc = subprocess.run([sys.executable, str(script)], capture_output=True, text=True)
    try:
        payload = json.loads(proc.stdout)
    except json.JSONDecodeError:
        messages.append(result("WARN", "check_trade_log_gate output 파싱 실패"))
        return
    violations = payload.get("violations", [])
    if proc.returncode == 0 and not violations:
        messages.append(
            result(
                "OK",
                f"trade log gate OK (provenance {payload.get('checked', 0)}건 "
                f"+ timing {payload.get('timing_checked', 0)}건 검증)",
            )
        )
    else:
        for v in violations[:5]:
            messages.append(result("FAIL", f"trade log gate: {v}"))
        if not violations and proc.returncode != 0:
            messages.append(result("WARN", "check_trade_log_gate 비정상 종료(violation 미보고)"))


def audit_kakao_equity_repetition(messages: list[str]) -> None:
    """카톡 발송 평가금액 반복 대사 (2026-08-05 사용자 보고 '항상 똑같은 금액' 재발 방지).

    send_kakao 가 원장에 남기는 equity(발송 시점 스냅샷 마크 값)를 어제 슬롯끼리 비교 —
    3개 이상 슬롯이 원단위까지 동일하면 마크 경로가 죽었거나 스냅샷이 멈춘 것(WARN).
    equity 필드가 없는 구버전 원장 행은 건너뛴다(시행 초기 무경보).
    """
    ledger_path = ROOT / "state" / "notify_log.jsonl"
    if not ledger_path.exists():
        return
    yesterday = (datetime.now(KST).date() - timedelta(days=1)).isoformat()
    if not is_business_day(datetime.now(KST).date() - timedelta(days=1)):
        return
    equities: list[tuple[str, int]] = []
    for raw in ledger_path.read_text(encoding="utf-8").splitlines():
        try:
            e = json.loads(raw)
        except json.JSONDecodeError:
            continue
        if not (isinstance(e, dict) and e.get("event") == "send" and e.get("ok")):
            continue
        if not str(e.get("ts", "")).startswith(yesterday):
            continue
        eq = e.get("equity")
        if isinstance(eq, (int, float)) and str(e.get("slot")) in ("09", "12", "15", "18"):
            equities.append((str(e.get("slot")), int(eq)))
    if len(equities) < 3:
        return
    values = [eq for _, eq in equities]
    if len(set(values)) == 1:
        slots = ", ".join(s for s, _ in equities)
        messages.append(result(
            "WARN",
            f"카톡 평가금액 반복 발송 의심(어제 {yesterday}): {slots}시 슬롯 {len(equities)}건이 "
            f"모두 {values[0]:,}원 — mark_to_market 경로 또는 스냅샷 갱신 점검 필요",
        ))
    else:
        messages.append(result("OK", f"어제 카톡 평가금액 슬롯별 갱신 확인({len(equities)}건 발송)"))


def audit_dynamic_reprice(messages: list[str]) -> None:
    """동적 재산정 밴드 신선도 + 고위험 신호 표면화 (policy.dynamic_reprice v2.28).

    - dynamic_bands.json 이 스냅샷보다 26시간 넘게 낡으면 재산정 미실행 WARN
      (fetch_prices 워크플로·routine 양쪽에서 산출되므로 하루 이상 공백은 배선 문제).
    - target_exhausted(목표 소진) 신호가 떠 있으면 INFO 로 나열 — 처리 의무는 18시
      §2-2 의 몫이고, 여기서는 '신호가 존재하는데 리포트가 침묵'하는 상태를 감사가
      매일 볼 수 있게만 한다(신한지주 215% 방치 유형의 무음 재발 방지).
    """
    bands = load_json("state/dynamic_bands.json")
    if bands is None:
        messages.append(result("INFO", "dynamic_bands.json 없음(시행 초기) — 다음 수집부터 산출"))
        return
    snapshot = load_json("state/market_snapshot.json") or {}
    try:
        bands_ts = datetime.fromisoformat(str(bands.get("as_of")))
        snap_ts = datetime.fromisoformat(str(snapshot.get("as_of")))
        lag_h = (snap_ts - bands_ts).total_seconds() / 3600
    except (TypeError, ValueError):
        lag_h = None
    if lag_h is not None and lag_h > 26:
        messages.append(result(
            "WARN",
            f"dynamic_bands 재산정 공백 {lag_h:.0f}시간(스냅샷 대비) — fetch_prices/routine 배선 점검",
        ))
    exhausted = []
    for ticker, t in (bands.get("tickers") or {}).items():
        if not isinstance(t, dict):
            continue
        for sig in t.get("reprice_signals") or []:
            if isinstance(sig, dict) and sig.get("code") == "target_exhausted":
                exhausted.append(f"{t.get('name') or ticker}")
    if exhausted:
        messages.append(result(
            "INFO",
            "목표 소진(target_exhausted) 신호 활성: " + ", ".join(exhausted[:4])
            + " — 18시 §2-2 3택(익절 판정/재산정 REPRICE/트레일링 전용 전환) 당일 결정 의무",
        ))
    else:
        messages.append(result("OK", "동적 재산정 고위험 신호 없음"))


def audit_merge_conflicts(messages: list[str]) -> None:
    """auto_merge rebase 충돌 마커 표면화 (plan Phase 2-4, 진단 P6).

    auto_merge 는 충돌 시 state/merge_conflicts.jsonl 에 마커를 커밋한다 — 이전엔 실패가
    '아무 일도 안 일어남'이라 산출물이 세션 브랜치에 무음 고립됐다. 최근 3일분만 WARN.
    """
    path = ROOT / "state" / "merge_conflicts.jsonl"
    if not path.exists():
        return
    cutoff = (datetime.now(KST).date() - timedelta(days=3)).isoformat()
    recent: list[dict] = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        try:
            e = json.loads(raw)
        except json.JSONDecodeError:
            continue
        if isinstance(e, dict) and str(e.get("ts", ""))[:10] >= cutoff:
            recent.append(e)
    if recent:
        detail = "; ".join(
            f"{e.get('branch', '?')}({str(e.get('ts', ''))[:16]})" for e in recent[-4:]
        )
        messages.append(result(
            "WARN", f"routine 자동 머지 충돌(최근 3일): {detail} — 세션 브랜치 수동 검토 필요",
        ))


def audit_policy_freeze(messages: list[str]) -> None:
    """정책 동결 게이트 상태 (Stage 0 — reports/2026-09-02-pipeline-review.md D-1).

    check_policy_freeze.py 와 같은 판정을 감사 리포트에 표면화한다. 동결 위반은 FAIL —
    CI(auto_merge·pipeline_audit lessons-gate)가 main 도달을 이미 막지만, 세션 브랜치에
    고립된 위반 커밋도 사람이 보게 한다.
    """
    freeze_path = ROOT / "state" / "policy_freeze.json"
    if not freeze_path.exists():
        messages.append(result("INFO", "policy freeze 미설정(state/policy_freeze.json 없음)"))
        return
    try:
        sys.path.insert(0, str(ROOT / "scripts"))
        import check_policy_freeze as cpf  # 모듈 재사용
        fz = cpf.load_freeze() or {}
        if not fz.get("active"):
            messages.append(result("INFO", f"policy freeze 비활성(since {fz.get('since')})"))
            return
        cur = cpf.normalized_policy()
        how = cpf.accepted(fz, cpf.digest(cur))
        if how == "baseline":
            messages.append(result(
                "OK", f"policy freeze 유지 — baseline v{fz.get('baseline_version')} since {fz.get('since')} "
                      f"(backlog {len(fz.get('backlog') or [])}건)"))
        elif how:
            messages.append(result(
                "OK", f"policy freeze 유지 — kept 가설 반영분({how}), 사후 점검 "
                      f"{(fz.get('pending_apply') or {}).get('post_check_after')} 이후"))
        else:
            changed = cpf.top_level_diff(fz.get("baseline_key_sha256", {}), cur)
            messages.append(result(
                "FAIL", f"policy freeze 위반 — config/policy.json 이 baseline v{fz.get('baseline_version')} 과 다름: "
                        f"{', '.join(changed) or '(본문)'} — 되돌리거나(kept 가설 반영이면 --apply 기록) 사람이 check_policy_freeze.py --init 으로 재설정"))
    except Exception as exc:  # noqa: BLE001
        messages.append(result("WARN", f"policy freeze 판정 실패: {exc}"))


def audit_shadow_account(messages: list[str]) -> None:
    """그림자 계좌 신선도 (Stage 0 — D-2). fetch_history.yml 이 평일 매일 재계산·커밋한다.

    3거래일 넘게 묵으면 WARN — Stage 0 판정(라이브 vs 그림자)의 표본이 조용히 끊기는 것을 막는다.
    """
    path = ROOT / "state" / "shadow_account.json"
    if not path.exists():
        messages.append(result("WARN", "state/shadow_account.json 없음 — scripts/shadow_account.py 미실행(Stage 0 D-2)"))
        return
    try:
        d = json.load(open(path, encoding="utf-8"))
    except json.JSONDecodeError:
        messages.append(result("WARN", "state/shadow_account.json 파싱 실패"))
        return
    data_as_of = str(d.get("data_as_of") or "")[:10]
    today = datetime.now(KST).date()
    try:
        age = (today - datetime.strptime(data_as_of, "%Y-%m-%d").date()).days
    except ValueError:
        age = 99
    sf = d.get("since_freeze") or {}
    summ = "; ".join(
        f"{k}: {v.get('metrics', {}).get('trading_days')}일 {v.get('metrics', {}).get('total_return_pct')}% "
        f"(라이브−그림자 {v.get('vs_live', {}).get('live_minus_shadow_pp')}%p)" for k, v in sf.items())
    if age > 4:
        messages.append(result("WARN", f"그림자 계좌 stale — data_as_of {data_as_of}({age}일 전). fetch_history.yml 확인. {summ}"))
    else:
        messages.append(result("OK", f"그림자 계좌 갱신 {data_as_of} — {summ}"))


def audit_order_intents(messages: list[str]) -> None:
    """Stage 1 주문 의도 — 신선도 + 프로토콜 준수(무기입 의도·사유 없는 의도 밖 매매) (docs/plan_stage1.md §2)."""
    stage = None
    try:
        stage = json.load(open(ROOT / "state" / "stage.json", encoding="utf-8"))
    except Exception:
        return  # Stage 1 미착수
    path = ROOT / "state" / "order_intents.json"
    if not path.exists():
        messages.append(result("WARN", "state/order_intents.json 없음 — build_order_intents.py 미실행(Stage 1)"))
        return
    try:
        oi = json.load(open(path, encoding="utf-8"))
    except json.JSONDecodeError:
        messages.append(result("WARN", "state/order_intents.json 파싱 실패"))
        return
    today = datetime.now(KST).date()
    dd = str(oi.get("data_date") or "")
    try:
        age = (today - datetime.strptime(dd, "%Y-%m-%d").date()).days
    except ValueError:
        age = 99
    n = len(oi.get("intents") or [])
    unfilled = [i["id"] for i in oi.get("intents") or [] if not i.get("disposition")]
    owner = oi.get("execution_owner") or stage.get("execution_owner")
    if age > 3:
        messages.append(result("WARN", f"주문 의도 stale — data_date {dd}({age}일 전). fetch_prices/eod_backstop 워크플로 확인"))
    else:
        messages.append(result("OK", f"주문 의도 {dd} — {n}건(owner={owner}, 리밸런스일={oi.get('rebalance', {}).get('is_rebalance_day')}, 그림자 신호 {len(oi.get('shadow_signals') or [])}건)"))
    # 어제 이전 의도의 무기입은 채점 스코어카드가 집계 — 여기서는 최근 결과만 표면화
    sc_path = ROOT / "state" / "intent_scorecard.json"
    if sc_path.exists():
        try:
            sc = json.load(open(sc_path, encoding="utf-8"))
            c = sc.get("counts") or {}
            if c.get("ignored"):
                messages.append(result("WARN", f"주문 의도 무기입(ignored) {c['ignored']}건 / {c.get('intents')}건 — 루틴이 disposition 을 채우지 않았다(§0-I 프로토콜 위반)"))
            if c.get("off_intent_without_reason"):
                messages.append(result("WARN", f"의도 밖 매매 사유 미기재 {c['off_intent_without_reason']}건 — trade_log off_intent_reason 필수"))
            if c.get("intents"):
                messages.append(result("INFO", f"의도 채점 누적 {c['intents']}건 — 집행 {c.get('executed')} · 거부 {c.get('vetoed')} · 만료 {c.get('expired')} · 무기입 {c.get('ignored')} (adherence {sc.get('adherence_pct')}%)"))
        except Exception:
            pass


def main() -> int:
    messages: list[str] = []
    messages.append(f"Pipeline audit @ {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    data = audit_json_files(messages)
    audit_trade_log(messages)
    audit_trade_provenance(messages)
    audit_lessons_applied(messages)
    audit_reconciliation(messages)
    audit_weekly_alignment(data, messages)
    audit_reward_risk(data, messages)
    audit_portfolio_heat(data, messages)
    audit_trade_log_daily_mark(messages)
    audit_thesis(data, messages)
    audit_target_consensus(data, messages)
    audit_estimate_alignment(data, messages)
    audit_recovery_stage(data, messages)
    audit_market_data_tooling(messages)
    audit_prompts_and_scripts(messages)
    audit_reports(messages)
    audit_slot_matrix(messages)
    audit_state_schema(messages)
    audit_report_contract(messages)
    audit_context_budget(data, messages)
    audit_inference_loop(messages)
    audit_github_notify(messages)
    audit_kakao_equity_repetition(messages)
    audit_dynamic_reprice(messages)
    audit_merge_conflicts(messages)
    audit_policy_freeze(messages)
    audit_shadow_account(messages)
    audit_order_intents(messages)

    print("\n".join(messages))
    return 1 if any(m.startswith("[FAIL]") for m in messages) else 0


if __name__ == "__main__":
    raise SystemExit(main())
