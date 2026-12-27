# 데이터 소스

URL·파라미터·타임아웃은 각 fetch 모듈에 있다. 여기에는 상류가 실제로 어떻게 구는지(실측)와 쓰지 않기로 한 것만 적는다.

| 소스 | 용도 | 함정·실측 |
|-----|------|-----------|
| ICS (`SPURS_ICS_URL` / `F1_ICS_URL`) | 토트넘·F1 일정 | URL이 비공개 구독 링크라 로그에 남기지 않는다. F1은 시즌마다 URL을 바꿔야 한다(지나면 텔레그램). 취소된 GP는 `F1_SKIP_GPS`에 `연도:이름`으로 적는다(예: `2026:Bahrain,2026:Saudi`) — 연도 없는 항목은 무시하고 재시작할 때마다 텔레그램으로 한 번 알린다 |
| FotMob 공개 ICS | 대표팀 일정 | 날짜 미정 경기는 8일 밖이라 알림 대상이 아니다. 데이터 API는 쓰지 않는다([DECISIONS.md](DECISIONS.md)) |
| football-data.org | 결과·순위·H2H | 분당 10회. `/scorers`에는 0골 도움왕이 빠져서 도움은 ESPN에서 받는다 |
| ESPN (비공식) | 도움 순위, 예상 승률, 경기 스탯, 대표팀 라인업·이벤트·결과, 토트넘 선수 A매치 | `scoreboard?dates=`는 하루나 한 달만 되고 날짜 범위는 400(2026-12-23). 하루는 미국 동부시간 기준이다. 승률은 영·미 면허 북만(`espn_match_stats._LICENSED_BOOKS`), 그 밖이면 줄을 뺀다. 평점 필드는 없다(2026-12-17). 한글 이름은 선수 id → `kor_nt_names_espn.json` |
| Pulselive (토트넘 공홈 피드) | 라인업, 골·카드·교체, 결과 | 아래 "Pulselive 실측" |
| YinzCam | 라인업 2순위 | 부분 팀시트도 통과시킨다 |
| FPL bootstrap (비공식) | 라인업의 결장자 | 부상(`i`)·불투명(`d`)·징계(`s`)만 쓴다. `u`는 임대·이적. 날짜는 다친 날이 아니라 FPL이 소식을 올린 날 |
| Jolpica | F1 순위·결과 | `current/`는 경기 전에 다음 라운드로 넘어간다. `current/last/`를 읽는다(2026-11-08) |
| OpenF1 | F1 세션 결과 | 세션 30분 전~종료 30분 뒤 401(무료 티어). 예선의 `duration`은 [Q1, Q2, Q3] |
| F1DB (**CC BY 4.0 — 출처 표기 의무**) | F1 서킷 카드 | 새 릴리스 때만 받는다 |
| arkfunds / cathiesark / stockcircle | ARK | [PATTERNS.md](PATTERNS.md#ark-notes) |
| 한국투자증권 OpenAPI | 코스피 지수 | 평일 08:50~17:00에만 폴링, 그 밖에는 마지막 종가. Yahoo와 5% 넘게 벌어지면 텔레그램(채택은 KIS) |
| Naver Finance | 투자자별 매매동향 | 개장 직후 전부 0은 거래 없음이다. 당일 값은 18:00까지 움직인다 |
| Yahoo Finance | 지수·종목·차트 | `chartPreviousClose`는 2세션 전 값이라 못 쓴다. `=F` 연속 선물은 롤오버 날 옛 계약 종가가 섞여 근월물을 직접 읽는다 |
| CoinGecko | 코인 시세, 기업 BTC 보유량 | |
| smbs.biz | 고시환율 | 자정 뒤 통화별로 순차 발행한다. 4개 통화가 다 있는 날만 하루 캐시하고, 부분·과거 값은 30분만 쓴다 |
| 한은 / ECOS / 연준 | 기준금리 | 결정일 판정은 [OPS.md](OPS.md) "데이터·값" |
| SEC EDGAR | Strategy 공시 | UA에 연락처 필수(`SEC_CONTACT_EMAIL`). 접수는 평일 06~22시 ET |
| data.go.kr (기상청·천문연) | 단기예보, 특일 | 간헐 타임아웃이 흔하다. 키 만료로 오인하지 말 것 |
| Open-Meteo | 해외 날씨 | 지원하지 않는 timezone은 400 |
| AQICN | 국내·해외 공기질 | 국내 µg/m³는 미국 AQI 역산값, 원자료보다 약 1시간 늦다. 에어코리아는 무응답이 잦아 폐기(운영자 결정 2026-12-17). 이우는 관측소 없음, 광저우는 도시 피드가 멈춰 관측소 하나(@780)로 대신한다 |
| Nager.Date | 공휴일 | 휴장 판정에도 쓴다. 못 받으면 평일은 개장으로 본다 |
| Nexon forum (board 1039) | 블루 아카이브 | 브라우저 XHR 헤더를 다 갖추지 않으면 500 |
| escapefromtarkov.com / status | 타르코프 뉴스·서버 상태 | Steam 공지는 안 쓴다(같은 소식을 다른 제목으로 늦게 올려 겹침, 2026-12-26). `/api/services`는 잦게 흔들려 안 쓴다 |
| t.me/s/escapefromtarkovEN | 타르코프 본편 소식 | 공개 웹페이지라 구조가 바뀌면 멈춘다(6시간이면 텔레그램). 아레나·사이트 뉴스와 겹치는 글·짧은 점검 글은 거른다. 니키타 개인 글은 X에만 있어 제외(X 무료 읽기는 429·robots 금지, 2026-12-23) |
| t.me/s/FabrizioRomanoTG · hedgecat0301 · ehdwl | 토트넘 이적 소식 · 한국 증시 해설 · 미국 증시 해설 | 로마노는 하루 20건 안팎이라 토트넘 글만 거른다(언급 글 58건 중 이적 글은 절반 이하, 2026-08~12 실측). 한지영은 휴가 때 쉰다 |
| GitHub `Wilsman/tarkovcodes` | 타르코프 프로모코드 | 개인이 손으로 올리는 목록이다. 발표 뒤 4분·8분 만에 올라왔다(2건 실측, 2026-12). 비로그인 API는 IP당 시간당 60회 |
| Epic Games Store (비공식) | 무료 게임 | 할인율 0인 구간만 무료다. non-ipv4 호스트는 이 PC에서 DNS 실패 |
| booth-signal feed | Booth 무료 에셋 | 기본 UA는 403. "지금 무료"의 스냅샷이라 빈 목록이 정상일 수 있다(3일 연속 0건으로 수집기가 죽은 적 있음, 2026-09-16) |
| booth.pm 상품 JSON (비공식) | Booth 분류 | 404는 장애로 안 센다 |
| GDACS / USGS PAGER / JMA | 인명피해급 재난 | GDACS는 이벤트가 없으면 204, 재계산 때 30~50초. JMA 쓰나미는 실제 경보 행을 아직 못 봤다. 중국 CMA는 안정적 공개 API가 없어 범위 밖 |
| PUBG API | 전적 | 분당 10회, `/matches`는 제외 |
| Telegram | 운영자 알림 | `TG_ENV_PATH`의 `tg.env`. 없으면 조용히 건너뛴다 |

## Pulselive 실측

추측으로 비교하면 퇴장이 옐로로, 자책골이 우리 득점으로 나간다(200경기, 2026-09-19~20).

- 카드 `type`: `Yellow` / `StraightRed` / `SecondYellow`. `Red`는 없다.
- `goalType`: `Goal` / `Penalty` / `Own`. `Own`은 이득 본 팀 쪽에 상대 선수 id로 들어온다.
- 끝난 경기의 `period`는 연장·승부차기까지 갔어도 `FullTime`이고, `resultType`(`NormalResult` / `AfterExtraTime` / `PenaltyShootout`)으로 구분한다. 연장으로 가는 경기의 90분 종료 때 두 값이 어떻게 오는지는 **미확인**이다(끝난 경기만 봤다). 그래서 실시간 알림은 리그가 아니면 `NormalResult`로 멈추지 않고, 값이 바뀔 때마다 `Spurs phase` 로그를 남긴다.
- 승부차기 스코어는 `homePenaltyScore` / `awayPenaltyScore`. 킥은 `goals[]`에 없고, `ShootOut` 행은 그 시간대 경고다.
- 경기는 킥오프 ±10분에서 팀명 `Tottenham Hotspur` 정확일치로 찾는다(여자팀·U21 제외).
