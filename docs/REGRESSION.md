# 복구·감사 판정 기록

## 인코딩 손상 복구

한글·이모지 문자열이 깨졌으면 `git show HEAD:<path>`와 대조해 손상된 최소 범위만 git 원본으로 되돌린다. 복구 중에 문구 개선·재포맷을 섞지 않는다.

## 감사 보고 검증 기록

### 폐기된 감사 주장 (되살리지 말 것)

- dm_cache 오매핑 없음 — 키는 `str`로 일관(`utils/delivery._ensure_dm_cache`·`_sync_upsert`), 혼용돼도 miss일 뿐
- exrate 통화명 키 조회 — `utils/exchange._fetch_for_date`가 `params.get(symbol)`로 읽어 통화 자리가 밀리지 않는다
- feed_daily alert_window 추가 금지(매일 오탐) — 최초 포스트는 메시지가 삭제됐을 때만 일어난다. 루프 정지는 `check_loop_health`가 잡는다
- 중복 코드 점검(2026-12-23)에서 합치지 않기로 한 것 — `split_message` 두 벌(Discord·텔레그램은 글자 수 단위가 다름), `delivery._write_fanout_marker`(`save_json`은 잠긴 파일을 기다리며 이벤트 루프를 멈춤), 이름만 같은 `_when`·`_time_text`·`_format_kst_date`, 훅의 fail-open(고장 한 번에 모든 편집이 막힘)
- 같은 점검에서 합치지 않은 재시도 — `football_data`·`market`·`morning_fetch`·`pubg_fetch`는 상류마다 429 대기 규칙이 달라 각자 둔다
- 기술부채 점검(2026-12-26)에서 미룬 것 — ①`utils`가 `commands_*`를 부르는 5곳(`feed`·`subscribe_presenters`·`util_views`): 지금 고장이 없고, 함수 안 import를 파일 위로 옮기면 순환 import가 난다. 패널 기능을 크게 고칠 때 함께 푼다. ②긴 루프 `market_loop`·`rate_alert_loop`·`f1_standings_loop`: 발송 표시·되돌리기 순서가 얽혀 있어 그 기능을 고칠 때만 나눈다. ③`delivery._fan_out`: 재시도와 중복 방지가 맞물려 있어 나누지 않는다

### 에이전트 감사 보고 판정법

- 소비자 쪽 repo까지 grep한 뒤 판정한다.
- **"놓쳤다"는 기록과 "보낼 것이 있었다"는 다르다.** 유실을 주장하기 전에 실제 데이터를 본다.
- 무음 주장은 상류 로그와 다음 주기 재시도를 확인한 뒤에 낸다.
- 테스트 공백 주장은 파일 하나가 아니라 `tests/` 전체를 grep한 뒤에 낸다 — 의도된 설계를 고정한 핀을 "공백"으로 읽으면 그 핀을 깨는 수정이 나온다.
