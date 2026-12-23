# 운영 함정·확인 절차 (BBS + BBS-SCV, 이 머신 기준)

코드로 못 막는 운영 지식만 모음. 코드 규칙은 [CLAUDE.md](../CLAUDE.md), 루프는 [LOOPS.md](LOOPS.md), DB 복구는 [RECOVERY.md](RECOVERY.md).

## 프로세스·런처

- **운영 호스트**: 두 봇은 이 PC에서 돈다. 다른 PC는 DR 대기(시작프로그램 없음, 토큰 `.home-disabled`). `start-bots.vbs`는 `data/bots_host.txt`(git 미포함) 첫 줄이 그 PC의 `COMPUTERNAME`과 같을 때만 봇을 띄운다 — 파일이 없거나 이름이 다르면 조용히 안 띄운다. 호스트를 옮길 땐 옛 PC의 파일을 먼저 지우고 새 PC에 만든다(둘 다 있으면 같은 토큰으로 봇이 두 벌 뜬다).

- **런처**: 시작프로그램 `BBS_Bots.lnk` → `C:\DEV\BBS\start-bots.vbs`(숨김) → `BBS\run.bat` + `BBS-SCV\start_bot.bat`. vbs/bat 모두 멱등 — 이미 도는 봇은 건너뜀. 둘 다 재시작 루프다 — `start_bot.bat`은 종료코드 3(다른 브리지가 단일 인스턴스 락 보유)이면 멈춘다. 예약 작업 `BBS_Bots_Watch`(2026-12-20)가 같은 vbs를 10분마다 다시 돌려 죽은 런처를 되살린다 — 봇을 일부러 세워 둘 땐 `schtasks /change /tn BBS_Bots_Watch /disable`.
- **멈춤 자동 복구**(2026-12-20): BBS 루프가 20분 멈추면 SCV가 `!re`와 같은 절차로 재시작(1시간 간격, 계속 실패하면 2·4·6시간), SCV 생존 신호가 60분 끊기면 BBS가 브리지 프로세스를 종료해 `start_bot.bat`이 다시 띄운다. 둘 다 텔레그램으로 알린다.
- **재부팅 = 자동 복귀**: 자동 로그인(AutoAdminLogon=1, 2026-12-19 레지스트리 확인)이 켜져 있어 재부팅 뒤 시작프로그램이 두 봇을 띄운다(12-05·12-09·12-12 업데이트 재부팅 모두 약 1분 안에 복귀). 봇이 안 돌아오면 크롬 원격(서비스라 로그인 화면에서도 뜸)으로 들어가 로그인 상태부터 본다.
- **감시자 2개 = 크래시 루프**: `run.bat` 두 개가 뜨면 서로의 `bot.py`를 5분마다 죽인다. `logs/watchdog.lock` + 선행 감시자 카운트로 두 번째 인스턴스가 물러남. 진단: `logs/startup_error.txt` 꼬리 + `Get-CimInstance Win32_Process | ? CommandLine -like '*run.bat*'`.
- **venv `python.exe`는 런처 shim**: 봇마다 프로세스가 2개(shim + 베이스 인터프리터, 생성 시각 동일)로 보인다. 중복 인스턴스 아님.
- **`.bat` 편집 시 감시자 재기동**: cmd.exe는 배치 파일을 바이트 오프셋으로 읽으므로 실행 중 편집하면 다음 루프에서 깨진다. 편집 후 감시자 cmd + 봇을 죽이고 `run.bat`을 새로 띄울 것.
- **`requirements.txt` 핀과 `run.bat` 임포트 프로브(`"%VENV_PY%" -c "import ..."` 줄)는 같이 고친다**: 프로브에 있는 패키지를 핀에서만 지우면 매 기동이 "venv broken" 판정 → venv 재생성 → 그 패키지 없음 → 또 재생성으로 돈다.
- **에이전트 셸에서 봇을 직접 띄우지 말 것**: 자식 프로세스 트리라 세션이 끝날 때 같이 죽는다. 기동은 `Start-Process` detached 또는 운영자가 직접.
- **재시작 폭주 알림**: 부팅 시 `utils/ops_health`가 최근 1시간 재시작 4회 이상이면 텔레그램(폭주가 이어지면 시간당 1회). 놓친 정시 알림 통지(`check_missed_windows`)도 같은 모듈(`notification_state` `ops` 카테고리로 dedupe).
- **배포 재시작은 `logs/deploy.flag`를 먼저 터치**(`type nul > logs\deploy.flag`): 그 mtime 뒤 10분 안의 `bot start` 줄은 재시작 폭주 집계에서 빠진다. 텔레그램 `!re`는 스스로 터치한다 — 손으로 죽이고 띄울 때만 직접 한다.
- **배포로 봇을 죽이기 전에 `logs/fanout_inflight/`에 `*.json`이 없을 때까지 기다린다**(최대 60초): 파일 하나가 진행 중인 DM 팬아웃 하나다. 남은 채로 죽으면 다음 부팅 때 `DM fan-out interrupted: <label> <done>/<total>` 텔레그램 1회(`utils/delivery.report_interrupted_fanouts`).

## Discord

- **슬래시 커맨드 설명 확인**: `GET /applications/{id}/commands`의 `description` 필드를 본다.
- **기동 시 `tree.sync`는 유지**(가드 `tests/test_startup_and_sync.py`). 정상 운전에서 하루 0~2회라 429 없음.
- **시황 카드(`/bbs` 시황 버튼) 표시를 바꿨으면 데스크톱과 모바일에서 한 번씩 연다**: 표시층은 테스트로 고정하지 않으므로(2026-10-11 4라운드) 자산 목록, `MSTR` 줄과 `Gold/Silver` 정렬이 좁은 화면에서 접히는지는 사람이 본다.

## 데이터·값

- **금리 속보 결정일**(dedupe 키는 [LOOPS.md](LOOPS.md) `rate_alert_loop`): BOK 결정일은 차트 마지막 점(오늘)이 아니라 현재 금리 구간의 첫 점, Fed 결정일도 최신 성명일이 아니라 현재 금리를 처음 실은 성명일. 새 값이 마지막 기록 금리와 다른데 결정일이 30일 넘게 지났으면 잘못 읽은 행으로 보고 버린다(`market_rates._accept_rate`).
- **Yahoo 등락률**: 기준은 시세 날짜보다 앞선 마지막 일봉 종가, `=F`는 근월물 계약 값 — 상세는 [DATA_SOURCES.md](DATA_SOURCES.md) CoinGecko / Yahoo Finance 행.
- **data.go.kr(KMA·특일)**: 간헐 타임아웃이 흔함(2일간 79회). 키 만료로 오인하지 말 것 — 직접 GET으로 확인.
- **선수 한글 이름표**(`utils/pl_names_ko.json`, 토트넘 우선 `spurs_names_ko.json`): 기준은 ESPN 리그 등록 명단(25인 + U21 등록, 2026-12-20 618명). 여름·겨울 이적시장 마감 뒤 등록 기간이 끝나면 `scripts/pl_roster_new_names.py`로 빠진 선수를 뽑아 한국 통용 표기(성·이름 중 더 많이 불리는 쪽)로 추가한다. 등록 밖 아카데미 유스가 벤치에 들면 영어로 나오는 것은 의도다(운영자 확정 2026-12-20).

## Claude Code 훅

`scripts/hooks/`의 셋은 user 설정(`~/.claude/settings.json`)에 절대 경로로 걸려 있다(2026-12-20 — 프로젝트 설정에 걸면 하위 폴더에서 연 세션에서 통째로 꺼진다). 그래서 이 PC의 모든 세션(BBS-SCV 포함)에서 돈다. 셋 다 시스템 `py -X utf8`로 돌고 **stdlib-only**, 내부 오류는 stderr에 한 줄 남기고 exit 0(fail-open). 차단할 때마다 `C:\DEV\.claude\guard_log.jsonl`에 한 줄 남긴다(규칙 은퇴·오탐 판정의 근거). 다른 PC에서 개발 세션을 열려면 그 PC의 user 설정에 같은 등록이 필요하다.

- `block_shell_writes.py` — PreToolUse Bash. `.md`·`.py`·`i18n.json`에 대한 리다이렉트·`open(...,'w')`·`write_text`·`sed -i`·`tee`를 차단. heredoc이 이스케이프 한 겹을 벗기고 CRLF를 뒤집는 사고의 기계 가드. `git commit` heredoc 본문(커밋 메시지)은 스캔에서 뺀다.
- `block_korean_comments.py` — PreToolUse Edit|Write. `.py`의 주석·독스트링·logger 호출에 한글이 있으면 차단(`tokenize`, 조각이면 정규식 폴백). 문자열 리터럴은 통과.
- `check_py_syntax.py` — PostToolUse Edit|Write. 저장된 `.py`를 `.venv` 인터프리터(봇과 같은 버전)로 `compile`, 실패면 stderr를 Claude에 돌려준다. 인터프리터는 고친 파일에서 가장 가까운 조상 폴더의 `.venv`(BBS 3.14, BBS-SCV 3.11), 없으면 훅을 돌린 `py`, 둘 다 못 돌리면 통과.
- 오탐이면 우회하지 말 것 — 명령을 쪼개 다시 돌리고 `tests/test_hooks.py`에 PASS 케이스를 추가한 뒤 정규식을 좁힌다. 훅 판정 함수는 `check(payload)`로 순수하게 분리돼 있어 그 테스트가 직접 부른다.

## 테스트

- 테스트에서 실 DB는 `tests/conftest.py` autouse 가드가, `bss.env` 로드는 같은 파일의 dotenv 스텁이 막는다. `_startup`을 실행하는 테스트는 `tg_notify._send`를 스텁해야 한다 — 안 하면 실제 텔레그램으로 알림이 나간다(이쪽은 전역 가드가 없다).
- i18n: `utils/i18n.json`은 한국어 한 벌뿐이다. 실사용자는 한국어뿐.
- **실 DB는 `utils/database._guard_live_db`가 지킨다** — `bot.py`/alembic/`run_tests.py` 외 프로세스의 접근을 거부한다(우회 `BBS_ALLOW_LIVE_DB=1`). 재현은 pytest 안에서, 또는 `DB_PATH`를 임시 파일로 돌려서.
- **DB 가드는 실패 알림을 못 막는다.** `logs/*.py` 같은 일회용 렌더·시뮬 스크립트는 `utils.failure_alert`의 `record_failure`·`record_success`·`_save_state`를 루프 모듈 import 전에 스텁한다 — 안 하면 실 `data/failure_alert_state.json`에 기록되고 운영자에게 가짜 실패·회복 알림이 나간다.

## 비밀

- 로컬 `backup/pre-squash-full-history` 브랜치(양 레포)는 스쿼시 전 전체 이력 — **절대 push 금지**(제3자 PII·개인 수집기 포함). `git push --all` 쓰지 말 것.

- SCV 로깅 필터가 `bot<TOKEN>` 상시 마스킹.
- DB 백업(자동 일일 백업 + USB 미러)은 [RECOVERY.md](RECOVERY.md) "백업이 만들어지는 시점".

## 의존성

- `requirements.txt`는 직접 의존성만 고정하고, 전이 의존성까지 전부는 `requirements.lock`(pip freeze)이 `-c`로 묶는다(`run.bat`·`rebuild_venv.bat`). 패키지를 올리면 lock도 다시 뽑을 것. CI도 같은 lock으로 설치한다. 갱신 점검은 10세션마다 뜨는 규칙 점검(`~/.claude/hooks/rule_review_due.py`)이 세션 시작 때 같이 알린다 — dependabot은 PR이 병합 없이 닫히기만 해 2026-07-26 이후 멈춰 있어서 설정을 지웠다(2026-12-20). 올릴 때는 운영 venv가 아니라 임시 venv에서 전체 테스트를 먼저 돌리고, 봇을 멈춘 뒤 운영 venv에 설치한다(도는 중에는 `.pyd`가 잠겨 있다).
