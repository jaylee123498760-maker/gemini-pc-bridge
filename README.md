# PC Bridge (Gemini File IPC Bridge) v2

Gemini 같은 외부 AI가 **파일 하나를 쓰고 읽는 방식**으로 내 Windows PC를 제어하게 해 주는 백그라운드 트레이 앱입니다.
명령 실행·빌드, 스크린샷·OCR·화면 녹화, 창·모니터 제어, 클릭·키 입력, 클립보드·파일 작업, 시스템 정보·볼륨·알림, 시스템 소리 분석까지 처리합니다.

- 콘솔 창 없이 시스템 트레이(숨겨진 아이콘)에서만 실행됩니다.
- AI가 화면을 조작하는 동안 화면 상단에 **"Gemini가 화면을 조작 중"** 배너가 뜨고, 언제든 **Ctrl + Alt + Shift + Backspace**로 강제 중지할 수 있습니다.
- 블랙리스트/화이트리스트, 위험 명령 차단, 상세 로그 같은 설정을 **환경설정 창**에서 바로 바꿉니다 (재시작 불필요).

---

## 1. 설치

### A. 일반 사용자 — 설치 파일 (Python 필요 없음)
1. `PC-Bridge-Setup.exe`를 더블클릭합니다. 관리자 권한(UAC)은 필요 없습니다.
2. 기본 설치 위치는 `%LOCALAPPDATA%\PCBridge`이며, 원하면 바꿀 수 있습니다.
3. 설치 마법사에서 "Windows 로그인 시 자동 실행"을 선택합니다 (기본으로 체크돼 있음).
4. 완료 화면에서 **"바로 실행"**과 **"SKILL.md 열기"**를 체크하고 마칩니다.

제거는 Windows 설정 > 앱 > 설치된 앱 > PC Bridge > 제거에서 합니다. 제거하면 자동 실행 등록도 함께 해제됩니다.

### B. 소스 코드로 받은 경우 — `install.bat` 한 번
1. 폴더를 원하는 위치에 둡니다 (OneDrive 동기화 폴더 밖을 권장).
2. **`install.bat`을 더블클릭**합니다. 아래 작업을 자동으로 합니다.
   - `uv`가 없으면 폴더 안 `.uv\`에 내려받습니다 (PATH는 건드리지 않음).
   - 시스템 Python과 상관없이 **독립 Python 3.12 + `.venv`**를 만들고 패키지를 설치합니다.
   - 현재 폴더 경로로 `SKILL.md`를 생성합니다.
   - 로그인 시 자동 실행을 등록합니다 (HKCU `Run` 레지스트리의 `PCBridge` 값).
   - 트레이 앱을 실행합니다.
   - 옵션: `install.bat /noautostart`, `install.bat /norun`
3. 폴더를 옮겼다면 **`setup.bat`**으로 새 경로의 `SKILL.md`를 다시 만듭니다.

## 2. Gemini에 연결하기
1. Gemini에 **설치 폴더**를 연결합니다 (파일 읽기·쓰기 권한).
2. 설치 폴더의 **`SKILL.md`** 내용을 Gemini 채팅이나 Gem 지침에 붙여넣습니다. 이 PC의 실제 경로가 들어 있습니다.
3. "내 PC에서 파이썬 버전 확인해 줘"처럼 요청하면 됩니다.

## 3. 트레이 메뉴 (아이콘 우클릭)
| 메뉴 | 설명 |
|---|---|
| 상태 / 현재 작업 / 최근 완료 / 최근 강제 중지 | 표시용 |
| 일시정지 / 재개 | 새 명령 실행 보류 / 재개 |
| 지금 강제 중지 | 단축키와 같은 효과 |
| 방금 종료한 앱 다시 열기 | `logs/recovery.json` 기반 복구 |
| **환경설정...** | 설정 창 (X로 닫아도 브리지는 계속 실행) |
| SKILL.md 열기 / 설치 폴더 열기 / 로그 폴더 열기 | |
| 브리지 종료 | 하위 작업을 정리한 뒤 종료 |

## 4. 환경설정 (저장하면 즉시 적용)
설정 파일은 `%APPDATA%\PCBridge\config.json`에 있습니다. AI가 접근하는 브리지 폴더 **밖**에 두어서 AI가 보안 정책을 직접 고칠 수 없게 했습니다 (`PC_BRIDGE_CONFIG_DIR` 환경변수로 변경 가능).
- **상세 로그**
  - 로그 레벨: INFO 또는 DEBUG(받은 파라미터까지 기록)
  - 최대 용량(MB), 이전 로그 보관 개수, 보관 일수(지난 로그·작업 로그 자동 삭제)
  - 민감 텍스트 마스킹: 입력 텍스트, 클립보드, 비밀번호·토큰·카드번호 패턴
  - 로그 파일·폴더, `config.json`, `SKILL.md` 바로 열기와 `SKILL.md` 다시 생성
- **보안 정책**
  - 블랙리스트 모드(기본): 차단 목록만 막습니다.
  - 화이트리스트 모드: 허용 목록의 앱과 명령 패턴만 실행합니다.
  - 차단(보호) 앱과 허용 앱 목록을 편집합니다. 시스템 핵심 프로세스는 항상 종료가 막혀 있습니다.
  - 액션별로 허용·차단을 체크합니다.
  - 위험 셸 명령 패턴(정규식) 필터: `format`, `diskpart`, 드라이브 전체 삭제, `shutdown`, `bcdedit` 등이 기본으로 들어 있습니다.
  - 시스템 변경 허용(서비스·작업 스케줄러·레지스트리 쓰기, 기본 꺼짐)과 영구 삭제 허용을 정합니다.
- **오버레이 & 강제 중지**
  - 상단 배너 켜기·끄기와 불투명도, 미리보기
  - 강제 중지 단축키 (기본 `ctrl+alt+shift+backspace`)
  - 마우스 개입 감지 켜기·끄기와 민감도 (25~200px)
  - 강제 중지 후 자동 일시정지 (기본 켜짐), 강제 중지 시 백그라운드 작업도 중지할지 여부
  - Windows 시작 시 자동 실행

## 5. 강제 중지가 동작하는 방식
단축키를 누르거나 GUI 조작 중 마우스를 크게 움직이면 아래 순서로 처리됩니다.
1. 진행 중인 GUI 조작, 명령, 대기 작업을 즉시 중단하고 대기열의 후속 명령도 비웁니다. 눌린 키와 마우스 버튼은 자동으로 뗍니다.
2. `outbox/res_latest.json`에 `status:"error"`, `error:"stopped_by_user"`와 안내 메시지를 즉시 기록합니다.
3. `outbox/status.json`의 `last_stop`(이유, 시각, 중단된 id·action)과 `logs/bridge.log`에 기록합니다.
4. 상단 배너에 "⛔ 사용자에 의해 작업이 강제 중지되었습니다"를 1.5초 표시합니다.
5. 설정에 따라 자동으로 일시정지합니다. 트레이에서 '재개'를 누를 때까지 새 명령은 `paused` 상태로 기다립니다.

## 6. 폴더 구조
```
<설치 폴더>\
  PCBridge.exe  (설치판)  또는  bridge.py + .venv\  (소스판)
  SKILL.md               ← Gemini에 붙여넣을 스킬 (경로 자동 반영)
  inbox\cmd_latest.json  ← Gemini가 명령을 씀
  outbox\res_latest.json ← 결과 / live.log 실시간 출력 / status.json 상태 / results\ 보관
  jobs\                  ← 백그라운드 작업 로그
  media\shots|recordings|audio\
  logs\                  ← bridge.log, state.json, recovery.json
  cleanup_media.bat      ← 쌓인 스크린샷·녹화·녹음 정리
```
`PC_BRIDGE_DIR` 환경변수를 지정하면 데이터 폴더를 다른 곳으로 옮길 수 있습니다.

## 7. 명령줄
```
PCBridge.exe --gen-skill            (소스판: .venv\Scripts\python.exe bridge.py --gen-skill)
PCBridge.exe --autostart on|off|status
PCBridge.exe --settings             (실행 중인 브리지의 환경설정 창 열기)
PCBridge.exe --stop
PCBridge.exe --version
```

## 8. 개발자: 설치 파일 다시 만들기
`build_installer.bat`을 실행합니다. 먼저 `install.bat`으로 `.venv`를 만들어 둬야 합니다.
1. PyInstaller로 `dist\PCBridge\PCBridge.exe`를 만듭니다 (onedir, 콘솔 없음, Python 불필요).
2. Inno Setup으로 `dist\PC-Bridge-Setup.exe`를 만듭니다. Inno Setup이 없으면 winget으로 사용자 범위 설치를 시도하고, 그래도 없으면 `dist\PCBridge-portable.zip`을 만듭니다.

## 9. 액션 목록
v1 액션: `ping`, `run_shell`, `start_job`, `job_status`, `stop_job`, `list_jobs`, `list_windows`, `screenshot`, `ui_tree`, `ui_action`, `mouse_click`, `type_text`, `hotkey`, `open_url`, `launch_app`, `close_app`, `restore_last_app`, `audio_capture`, `wait`, `get_result`, `cancel`

v2 추가 액션: `mouse_move`, `mouse_drag`, `mouse_scroll`, `key_press`, `window_control`, `clipboard`, `file_ops`, `system_info`, `system_control`, `screen_record`, `screen_ocr`

자세한 파라미터는 `SKILL.md`와 `PROTOCOL.md`를 보세요.
