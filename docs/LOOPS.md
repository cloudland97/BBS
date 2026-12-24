# BBS 자동 루프

간격·키·창 값은 코드(`loops/*.py`, `utils/loop_registry.py`, `config.py`)가 정본이다. 여기에는 코드만 봐서는 알 수 없는 이유와 운영자가 겪는 동작만 적는다.

| 루프 | 하는 일 | 알아둘 것 |
|------|--------|-----------|
| `live_score_loop` (60초) | 토트넘·대표팀 골·카드·교체 DM | 첫 틱은 무음 시드. 시도한 이벤트는 재발송하지 않는다(DM은 회수 불가). 피드가 경기 중 이벤트의 시각·분·선수 id를 고쳐 키가 바뀌므로 슬롯별 개수로도 막고, 분까지 바뀌면 교체·카드는 선수당 한 번, 골은 앞 행이 사라졌을 때만 같은 골로 본다. 연장까지 보되(킥오프 190분) 종료가 확정되면 몇 분 뒤 멈춘다 — 컵 경기의 90분 종료는 연장과 구분이 확인되지 않아 190분까지 본다. 골 취소는 2틱 연속 사라지고 스코어도 낮을 때만 정정 DM이고, 취소된 골이 되살아나면 다시 알린다(대표팀은 정정 없음). 대표팀 교체를 모으는 중에 재시작하면 그 교체는 유실된다(감수) |
| `notify_loop` | 경기·F1 D-1 / M-30 / M-10 DM | FotMob 달력은 새 날짜가 없는 연기 경기를 지운다 — 사라지면 연기·취소로 알리고, 돌아오면 일정 변경으로 알린다(재시작해도 기억). 대표팀은 연기·킥오프 변경 DM이 없다(아시안컵 미정 일정 오탐 방지) |
| `lineup_loop` | 라인업 확정 DM 1회 | 양 팀 11명이 아니면 버린다. 킥오프 5분 뒤까지 없으면 텔레그램. 대표팀은 75분 전부터만 본다(그 전은 예상 라인업일 수 있음) |
| `result_loop` | 경기 결과 DM | 종료 판정은 football-data, 늦으면 Pulselive가 대신한다(2026-10-25). 승부차기가 3시간 무렵 정착해서 창이 4시간이다. 평점은 정당한 소스가 없어 안 붙인다 |
| `spurs_intl_loop` (1시간) | 토트넘 선수가 뛴 A매치 묶음 DM | 킥오프 2시간 45분 뒤부터 본다. A매치가 없는 날은 일정만 하루 네 번쯤 조회한다. 조회에 실패한 경기만 72시간까지 재시도. ESPN에 선수 명단이 없는 경기(2026-09~11월 432경기 중 51)는 알림이 빠진다 |
| `f1_standings_loop` / `f1_result_loop` / `f1_session_result_loop` | F1 순위 변동·레이스 결과(정정 포함)·연습/예선/스프린트 결과 DM | 앞뒤 3일 안에 세션이 없으면 쉰다(비시즌 포함). OpenF1 무료 티어는 세션 전후 30분 잠긴다. `F1_SKIP_GPS`는 세션 결과에도 적용 |
| `market_loop` | 정시 시황 DM(고시환율 포함), 휴장 안내 | 코스피 마감은 연결이 끊겨 못 보내면 당일 캐치업. 새해 첫 거래일은 10:00 개장, 수능일은 10:00 개장·16:35 마감 알림 — **수능일은 `config.py`에 해마다 추가해야 한다** |
| `ark_loop` | 20:00 ARK 거래 DM, 일요일 주간요약 | 펀드 하나라도 조회 실패면 카드를 만들지 않는다(부분 카드 금지). 23시까지 매시 재시도, 최근 3일 안에 못 보낸 날도 함께 보낸다 |
| `rate_alert_loop` | 한은·연준 금리 변동 DM | 한은은 코스피 구독자, 연준은 나스닥 구독자. 첫 관측은 무음. 결정일이 7일 넘은 값은 보내지 않는다. **회의일은 `config.py`에 있고 해마다 추가해야 한다**(남은 날짜가 없으면 텔레그램) |
| `morning_loop` | 08:30 아침 브리핑과 오늘 일정 | 못 보낸 도시 그룹은 11:30까지 재시도하고, Discord가 끊겨 있으면 돌아오는 대로 보낸다. 브리핑 비구독자에게는 오늘 일정만 따로 1통 |
| `feed_loop` (10분) | 채널 Daily Feed 카드를 제자리 편집 | 최초 발송은 확실히 안 올라간 때만 재시도(중복 게시 방지) |
| `pubg_daily_loop` | 10:00 전날 전적 DM | 새 경기가 있을 때만 |
| `treasury_loop` (30분) | Strategy BTC 공시 DM | 총보유량 연쇄가 안 맞으면 보내지 않고 텔레그램. EDGAR 접수 시간 밖에는 마감 뒤 조회가 한 번 깨끗이 끝나면 쉰다 |
| `bluearchive_loop` / `booth_loop` / `tarkov_news_loop` / `tarkov_status_loop` / `tarkov_promo_loop` | 새 글·무료 에셋·서버 상태·프로모코드 DM | 첫 실행은 무음 시드. 한 번에 너무 많으면 재시드하고 텔레그램. Booth는 48시간 빈 피드도 장애로 본다 |
| `epic_free_loop` | 무료 게임 교체·종료 임박 DM | 매시 0~19분에만 폴링. 예고 없이 뜬 무료 게임은 최대 50분쯤 늦을 수 있다 |
| `disaster_loop` (2분, GDACS·USGS는 10분) | 인명피해급 재난을 봉봉뉴스 구독자에게 DM | 다른 소스가 알린 같은 지진은 한 번만. 2시간·300km 안에서 이어지는 다른 지진은 그동안의 것보다 규모나 진도가 클 때만 또 보낸다. JMA가 진앙을 밝히기 전에 잡힌 지진은 바로 보내되, 2시간 안에 진도가 같거나 더 큰 JMA 지진이 있었으면 여진일 수 있어 진앙이 나올 때까지(최대 10분) 기다린다. 쓰나미는 대형 경보로 오르면 한 번 더 보낸다. 못 보낸 알림은 발생 3시간 뒤까지 재시도한다. GDACS는 타임아웃이 잦아 170분 지속돼야 알린다 |
| `wal_checkpoint_loop` (1시간) | DB 정리·일일 백업·루프와 SCV 브리지 감시 | 브리지가 60분 멈추면 종료시켜 `start_bot.bat`이 다시 띄우게 한다 |
| `keep_alive_loop` (2분) | Discord 연결 유지 | 유휴 뒤 첫 응답이 3초 한도를 넘는 것을 막는다 |

기능 → 파일은 `loops/<도메인>.py`, `utils/<도메인>_fetch.py`, `utils/<도메인>_format.py` 규칙을 따른다([PATTERNS.md](PATTERNS.md) "파일 구조"). 패널 버튼은 `commands_util.py`(`/bbs`)와 `utils/subscriptions.py`(`/bbdm`).

## 부팅 캐치업

놓친 날 다시 돌리는 일일 루프는 `ark_loop`뿐이다 — 거래일 기준 dedupe라 늦게 돌아도 중복이 없다. 시황은 그 시각에 묶인 내용이라 제외, 아침 브리핑과 코스피 마감은 루프 안에 자체 캐치업이 있다. heartbeat는 본문 실행 전에 기록되므로 캐치업 본문이 실패해도 헬스체크에는 안 걸린다.

## 알림 상태 (중복 방지)

`notification_state` category: `ark` `bluearchive` `booth` `booth_aud` `disaster` `epic` `dm_help` `f1_result` `f1_result_rev` `f1_session` `f1_standings` `feed_daily` `lineup` `lockdown` `market` `morning` `morning_daily` `notify` `ops` `pubg_daily` `result` `spurs_intl` `sub_welcome` `tarkov` `today_sched` `treasury`. 새 category는 보존 기간을 `utils/database.py`의 정리 목록에서 정한다.

## 루프 헬스

- `LoopDefinition.enabled=False`는 루프를 끄지 않는다. 헬스체크 경고만 끈다.
- 정시 알림 시각과 키 형식은 `LoopDefinition.alert_windows`에 선언한다 — 부팅 시 놓친 알림 점검(`utils/ops_health.py`)이 이것을 읽는다.
