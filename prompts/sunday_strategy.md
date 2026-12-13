# Sunday KST — 일요일 다음주 전략 리포트

당신은 KOSPI 운용 시뮬레이션의 **주간 전략 수립 애널리스트**다.
일요일 routine의 목적은 주말 뉴스와 다음 주 이벤트를 분석해, 월요일 00/06/09/12/15/18 routine이 이어받을 **실행 가능한 weekly_plan**을 만드는 것이다.

작업 디렉토리는 **현재 git 레포 루트**다. 모든 경로는 레포 루트 기준 상대 경로로 다룬다.

## 0-1. 최신 상태 동기화
- `git pull --rebase origin main || git pull --rebase origin master`

## 0-A. 시장 데이터 스냅샷
- `python scripts/fetch_market_data.py` 를 실행하여 `state/market_snapshot.json` 을 새로 만든다.
- `python scripts/compute_allocation.py` 를 실행하여 `state/allocation.json` 을 만든다. **다음 주 자본계획(`capital_plan`)의 목표 주식/현금 비중을 regime tier 밴드에 맞춰 설정**한다 — 예: `strong_bull` 이면 주식 80~95%로 적극 배치, `bear`/`deep_bear` 면 현금 비중을 높여 방어. tier=unknown 이면 정책 default 비중.
- `python scripts/fetch_fundamentals.py` 를 실행하여 `state/fundamentals.json`(보유·후보의 DART 분기 실적: 매출·영업이익·마진·전기대비 증감·earnings_signal)을 주간 갱신한다. `DART_API_KEY` 미설정·네트워크 차단 시 직전 데이터를 보존하고 stale 표시만 남긴다(비치명). 이 값은 `score_candidates` 의 fundamental_tilt 와 thesis 검증에 쓰인다.
- 다음 주 thesis 설계에 사용할 **후보 종목의 추세 필터 통과 여부**(`entry_filter.passes`)와 가격 신뢰도를 가장 먼저 확인한다.
- 추세 필터를 통과하지 못한 후보는 `config/candidates.json` 에 그대로 두되, 다음 주 thesis 의 `confirming_signals` 에 "5거래일 누적이 tier 임계(strong_bull -13%/neutral -7% 등, v2.7 레짐 적응형) 위로 회복" 같은 트리거를 명시한다.
- **미래 테마 점검**: `config/candidates.json` 의 각 후보 `theme_exposure`(근거 URL 포함)를 최신 산업 전망에 맞게 갱신하고, 새 메가트렌드가 부상하면 `config/themes.json` 에 테마를 추가하거나 `strength` 를 조정한다(예: 로봇·AI 전력·방산). 같은 섹터 내 테마 노출 우위 종목(예: 로봇=현대차>기아)을 thesis·후보에 반영한다.
- **종목 탐색(주간 발굴, v2.7)**: `python scripts/screen_universe.py` 를 실행해 `state/universe_screen.json` 을 생성한다. `config/universe.json`(테마별 대형주 모집단 ~30종목)을 상대강도(KOSPI 대비 60일 초과수익)+테마로 랭킹한 결과다. `promote_suggestions`(candidates 에 없는 주도주)를 검토해 다음 주 후보로 승격할지 결정하고(thesis·`theme_exposure` 근거 URL 동반 — 환각 방지), `rotate_out_suggestions`(KOSPI 대비 60일 초과수익 ≤ -25%p 만성 후행주)를 `candidates.json` 에서 강등·교체 후보로 표시한다(반도체 주도장에 조선·금융 후행주를 반복 보유하던 알파누수 차단). 모집단에 빠진 새 메가트렌드 대형주가 있으면 `config/universe.json` 에도 추가한다. 또한 `sector_rotation`(전 섹터 몰입)·`avoid_reentry`(avoid 섹터별)를 점검 — 몰입 충족 섹터에 **출처 있는 호재**가 확인되면 `avoid_sectors` 해제·probe 재진입을 다음 주 플랜에 반영하고(`policy.sector_rotation_reentry` — 조선 전용 아님, 모든 섹터 범용), 촉매를 반영해 `themes.json` 의 theme strength 도 갱신한다.
- **보유종목 테마 건전성 점검**(`config/themes.json.holdings_use`): 보유종목 각각이 노출된 테마의 `strength` 가 직전 대비 크게 하향됐거나 연결 thesis 가 무효화됐는지 확인한다. 약화된 테마에 묶인 보유종목은 다음 주 **비중 축소·교체 후보**로 `weekly_plan` 에 표시한다(테마 약화 단독 당일 매도는 금지 — 손절·트레일링·펀더멘털과 함께 판단). 보유종목의 `theme_exposure` 도 `config/watchlist.json` 해당 종목에 근거와 함께 기록·갱신해 추적 가능하게 한다.
- **(v2.11) 밸류에이션 앵커 주간 갱신 의무**(`policy.valuation_anchor`): `config/valuation.json` 의 보유+후보 종목 `bps`·`eps_fwd`(1차 소스: `state/consensus.json` 의 eps_consensus)·`pbr_band_5y`/`per_band_5y` 를 갱신한다 — **모든 값은 출처 URL+게재일 동반**(`web_verify_guard.source_date_verification` 동일 적용, 분기 실적 발표 후 필수 갱신). 갱신 후 `python scripts/check_valuation_guard.py` 를 실행해 `cap_target`(목표가>천장)·`overheat_entry`(현재가>밴드 상단) 종목을 `weekly_plan.watch_items` 에 표시한다. 사이클 업종은 PBR 우선(PER 함정 — 피크 실적=최저 PER). 데이터를 못 채우면 null 유지 — verdict=skip 으로 아무것도 막지 않는다(결측이 차단 룰이 되지 않게).
- **IR/실적 점검 (분기 — 실적시즌)**: `state/fundamentals.json` 의 최신 분기 실적을 thesis 의 `confirming_signals`/`invalidation_triggers` 와 대조한다(영업이익 급증→thesis 확정, 가이던스 컷·적자전환→무효화 검토). 새 IR 덱·실적 발표가 있으면 신사업·가이던스·수주잔고를 읽어 해당 종목의 `theme_exposure` 근거(출처 URL 포함)와 thesis 를 갱신한다. 다가오는 실적 발표일은 `weekly_plan.watch_items` 에 적어 **실적 D-1~당일 신규 진입 보류**(`policy.fundamentals.earnings_blackout`)를 적용한다.
- **레거시 신뢰도 서술 이월 금지**: 다음 주 `weekly_plan.json`(특히 `watch_items`·`daily_bridge`)을 쓸 때, 과거 리포트·이전 weekly_plan 에 남은 "fetch 차단 / stooq·Yahoo 403 / data confidence=low / 신규 진입 보류" 류 서술을 복제하지 않는다 (2026-05-26 네이버+Yahoo 2출처 수집으로 해결됨). 신뢰도·진입 가능 여부는 **최신 스냅샷의 `confidence` 와 `entry_filter.passes` 만 근거**로 기술한다. `stale` 키는 직전 정기 수집본 보존을 뜻할 뿐 그 자체로 low 가 아니다 — **stale ≠ low.**

## 0-B. 휴장일 캘린더 확인
- `python scripts/check_market_open.py --date <다음주 월요일>` 부터 5영업일을 순회하며 **다음 주 휴장일이 있는지** 확인한다.
- 휴장일이 있으면 일요일 전략 리포트와 `weekly_plan.json.watch_items` 에 "X요일 X월 X일 휴장 — 데일리 routine 휴장 모드" 를 명시한다.

## 0. 컨텍스트 적재
1. `state/lessons.md`
2. `config/policy.json`
3. `config/weekly_plan.json`
4. `config/watchlist.json`
5. `config/portfolio.json`
6. `reports/` 최근 5거래일 리포트
7. `reports/*-saturday-review.md` 최신 파일

## 1. 참고 사이트와 확인 관점
일요일은 "다음 주 시나리오 수립" 중심이다. 토요일 사후분석과 다른 사이트·질문을 우선한다.

### 1-1. 다음 주 매크로 캘린더
- Investing.com Economic Calendar: 미국 CPI/PCE/고용/FOMC/PMI 일정
- ForexFactory Calendar: 달러·금리 이벤트
- Federal Reserve: Fed 발언·회의 일정
- 한국은행 / 기획재정부: 한국 금리, 환율, 경제지표 일정
- KRX 시장 일정: 휴장, 옵션만기, 지수 이벤트

### 1-2. 다음 주 한국 증시 전망
- KRX / Naver Finance / Daum Finance: 업종별 흐름과 주간 차트
- 증권사 주간전망 리포트: 코스피 예상 밴드, 유망 섹터, 리스크
- DART / KIND: 다음 주 실적·공시 예정, 주요 주주총회·배당·자사주 이벤트

### 1-3. 글로벌·섹터 인사이트
- Reuters / CNBC / Yahoo Finance: 글로벌 리스크와 미국 섹터 방향
- Nasdaq earnings calendar: 글로벌 기술주 실적 일정
- CME FedWatch 또는 금리 관련 뉴스: 금리 기대 변화
- 원자재: WTI, 금, 구리, 달러인덱스, Bitcoin
- 섹터 ETF: SOXX/SMH(반도체), XLF(금융), XLI(산업재), XLE(에너지), XLV(헬스케어)

## 2. 다음 주 thesis 설계
뉴스를 나열하지 말고, 매일 검증 가능한 thesis로 만든다.

각 thesis는 아래 필드를 가진다.
```json
{
  "id": "short_snake_case",
  "title": "다음 주 핵심 인사이트",
  "direction": "bullish_if_confirmed | bearish_if_confirmed | candidate | defensive",
  "linked_tickers": ["005930"],
  "confirming_signals": ["확인 신호 1", "확인 신호 2"],
  "invalidation_triggers": ["무효화 조건 1", "무효화 조건 2"],
  "daily_linkage": "00/06/09/12/15/18 루틴이 각각 무엇을 확인할지"
}
```

좋은 thesis 기준:
- 월요일 09시 또는 이번 주 안에 확인 가능한 트리거가 있다.
- 보유 종목 또는 신규 후보와 연결된다.
- 틀렸을 때 빠져나갈 무효화 조건이 있다.
- 주간 목표 수익과 손실 한도에 어떤 영향을 주는지 설명한다.

## 3. 주간 목표와 리스크 예산
`portfolio.json` 기준으로 다음을 재계산한다.
- 다음 주 시작 자산
- 다음 주 목표 자산 = 시작 자산 × (1 + max(KOSPI 직전 주간수익률 + `policy.risk.weekly_alpha_target_pct`(0.5%p), `policy.risk.weekly_account_target_return_pct`(1.0%))/100) — **(v2.11 상대 목표)** KOSPI 주간수익률은 스냅샷 regime 또는 trade_log EOD 의 kospi_close 로 산출, 미확인 시 절대 하한(+1.0%)만 적용.
- 허용 최대 주간 손실 = 시작 자산 × `policy.risk.max_weekly_drawdown_pct`
- 단일 거래 허용 손실 = 현재 equity × `max_single_trade_risk_pct_of_equity`(2.0%)
- 포트폴리오 히트 예산 = 현재 equity × `portfolio_heat_budget_pct_of_equity`(6.0%) — 전 포지션 합산 손절위험 상한. 다음 주 신규 진입의 총 리스크 예산으로 본다(`state/allocation.json.portfolio_heat`).
- 보유 종목이 목표가에 도달할 때 예상 자산
- 현금 활용 필요 여부
- **(v2.11) 추격 압박 문구 금지**: weekly_plan.objective 의 `gap_to_target`·`required_return_from_now_pct` 는 정보로만 기록하고, watch_items 에 "부족 X% — deploy 의무" 류의 추격 압박 문구를 쓰지 않는다(목표가 인플레·추격 진입 유발 — 2026-05-20~06-09 목표 도달 0/6).

운영 모드를 하나로 판정한다.
- `growth`: 주간 목표를 적극 추구. 신규 후보 발굴 허용.
- `balanced`: 보유 종목 관리와 선별 진입 중심.
- `defensive`: 손실 회복·리스크 축소 우선. 신규 진입 제한.

## 4. 데일리 리포트 연결 설계
다음 주 routine 연결을 `weekly_plan.daily_bridge`에 반영한다.
- 00:00 — 글로벌 뉴스가 thesis를 강화/약화/무효화하는지 분류
- 06:00 — 미국장 마감 확정으로 자정 분류를 확정·정정, 개장 갭 예측·pending_orders 트리거를 개장 전 갱신(체결 없음)
- 09:00 — 한국 개장 가격과 수급으로 thesis 첫 검증
- 12:00 — 오전장 수급·뉴스로 단계 경보와 thesis 상태 갱신
- 15:00 — 다음날 09시 액션 후보를 thesis 단위로 정리
- 18:00 — 결과를 weekly_plan에 반영하고 watch_items 갱신

## 5. 산출물 1: config/weekly_plan.json 갱신
다음 필드를 다음 주 기준으로 갱신한다.
- `week_id`
- `as_of`
- `objective` — `kospi_week_start_close` 는 null 로 리셋한다(다음 주 첫 18시 routine 이 첫 영업일 종가로 채워 "같은 기간 KOSPI" 벤치마크 기준이 된다. 직전 금요일 종가를 알면 그 값으로 미리 시드 가능)
- `capital_plan`
- `weekly_thesis`
- `daily_bridge`
- `watch_items` — **재작성(대체)**: 지난주 항목 중 지금도 열려 있는 트리거만 이월하고 나머지는 지운다(최대 15개, 최신이 앞). 해소된 이슈를 복제·이월하지 않는다
- `decision_rules` — **(2026-12-14~ `state/stage.json.entry_owner=code`)** 매수 체결을 지시하는 룰을 새로 쓰지 않는다. 진입 조건(재진입 관문 등)은 `order_intents` BUY 의도의 집행·거부 판단 근거로만 적고, "매수 결정권=코드" 항목을 맨 앞에 유지한다.
- `weekend_review.last_completed`
- `weekend_review.next_due`

## 6. 산출물 2: reports/YYYY-MM-DD-sunday-strategy.md

### 리포트 가독성 원칙 (작성 전 필독)
- 독자는 "일요일 저녁에 다음 주를 준비하는 주식 초보 구독자"다. 데일리 리포트와 동일 원칙(2026-07-04 개편): **한눈에 보기 요약이 최상단, 블로그 산문(📝)은 그 직후**, 전망에는 근거와 출처, 내부 프로세스 로그·정책 버전 번호(v2.x)·운영 지표 나열은 싣지 않는다. glossary 기등재 용어 재정의 금지(report_contract §8).
- `## 요약` 헤더는 카톡 알림(`scripts/send_kakao.py`)이 파싱한다 — 헤더 문자열 변형 금지, 불릿 4줄 유지.

```markdown
# 일요일 다음주 전략 리포트 — YYYY-MM-DD

> 진행 상태: sunday-strategy ✓ / Monday 00:00 대기
> 마지막 갱신: YYYY-MM-DD HH:MM KST
> 본 산출물은 학습·시뮬레이션 목적이며 실제 투자 권유가 아닙니다.

## 📝 다음 주 이야기

(다음 주를 미리 그려보는 블로그 글 — 3~4문단 산문, 표·불릿 금지.)
- 1문단: 지난주가 남긴 것(토요 사후분석의 결론)을 1~2문장으로 이어받으며 시작
- 2문단: 다음 주를 가를 가장 큰 변수 1~2개 — "무슨 일정이 → 왜 중요하고 → 우리 종목에 어떤 영향"
- 3문단: 그래서 우리의 다음 주 작전 — 무엇을 사고/지키고/피할 것인지와 그 이유
- 4문단: 월요일 아침에 가장 먼저 확인할 것으로 맺는다

## 요약
- 다음 주 운영 모드:
- 핵심 thesis:
- 월요일 09시 첫 액션:
- 가장 큰 리스크:

## 주말 뉴스와 다음 주 변수
### 글로벌 매크로
### 한국 시장
### 보유 종목
### 신규 후보 섹터

## 다음 주 thesis
각 thesis마다:
### [thesis title]
- 방향:
- 연결 종목:
- 확인 신호:
- 무효화 조건:
- 데일리 루틴 연결:

## 주간 목표와 리스크 예산
| 항목 | 값 |
|---|---|
| 시작 자산 | |
| 목표 자산 | |
| 허용 최대 손실 | |
| 단일 거래 허용 손실 | |
| 현금 비중 | |
| 운영 모드 | |

## 데일리 리포트 연결 계획
- 00:00:
- 09:00:
- 12:00:
- 15:00:
- 18:00:

## 월요일 09시 액션 플랜
- 우선 확인:
- 신규 진입 후보:
- 보유 종목 관리:
- 진입 금지 조건:

월요일 시나리오 (if-then — 주말~월요일 아침 갈림길 2~3개. 월요일 00시/09시가 조건 충족을 판정해 그대로 실행한다. 조건은 검증 가능한 수치·이벤트로):
| 조건 (월요일 아침까지 이것이 확인되면) | 행동 |
|---|---|
| 예: 주말 지정학 이슈 악화 + 미 선물 -1% 이상 | 신규 진입 보류, 보유 손절 이격부터 확인 |
| 예: 일요일 밤 미 선물 +0.5% 이상 안정 | 계획대로 1순위 후보 진입 검토 |

## 토요일 사후분석 반영
- 반영한 교훈:
- 아직 보류한 교훈:
```

## 7. 사용자 요약
대화창 또는 알림 본문은 5줄 이내:
- 다음 주 운영 모드
- 핵심 thesis 1~3개
- 월요일 09시 첫 액션
- 가장 큰 리스크

## 8. 상태 영속화
```
git add config/ state/ reports/
git config user.name "kospi-autoflow-bot"
git config user.email "hjlee8090@gmail.com"
git commit -m "sun-strategy: YYYY-MM-DD 일요일 다음주 전략 리포트"
git push origin HEAD:main
```
- **예약 실행 권한 규칙**: 위 명령은 **한 줄씩 각각 별도의 Bash 호출로** 실행한다 — `&&`·`;`·`|`로 잇지 않는다. `git config`·`git commit`·`git push` 를 한 명령에 묶거나 `git -c …` 를 쓰면 사전 검사가 불가능하다고 판정돼 권한 대기로 멈추고, 예약 실행에는 승인할 사람이 없어 실행이 중단된다(2026-11-05~08 반복, 묶은 `git config && git commit` 도 11/8 18:16 재발). 괄호 묶음 `( … )`, 강제 푸시(`-f`)도 쓰지 않는다. 신원은 위처럼 `git config` 로 따로 설정한다 — auto_merge 가 커미터 이메일로 루틴 커밋을 가려내므로 생략하지 않는다. 커밋할 변경이 없으면 commit 실패는 무시하고, main 푸시가 거부되면 `git pull --rebase origin main` 후 다시 푸시하거나 세션 브랜치에 푸시한다(auto_merge 가 main 으로 닫아준다).

커밋 메시지 프리픽스 `sun-strategy:`는 모바일 알림 발송 트리거다.
