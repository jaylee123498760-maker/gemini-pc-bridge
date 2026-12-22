# PC Bridge v2 — 통신 규약 (Gemini용 요약)

기본 폴더: 설치 폴더 (PCBridge.exe 또는 bridge.py 가 있는 폴더, 또는 환경변수 `PC_BRIDGE_DIR`). 실제 경로는 생성된 `SKILL.md` 에 들어 있습니다.

## 1. 명령 보내기 → `inbox/cmd_latest.json`
```json
{
  "id": "20261221_153500_001",
  "session": "pc-control",
  "summary": "트레이에 보일 1줄 요약",
  "action": "run_shell",
  "params": { "command": "python --version" }
}
```
- **id는 매번 새 값**으로 쓰세요. 같은 id는 다시 실행하지 않습니다 (재시작 후에도).
- 브리지는 0.2초마다 이 파일을 확인합니다. 브리지가 꺼진 동안 5분 넘게 묵은 명령은 실행하지 않습니다(`stale_command_skipped`).

## 2. 결과 읽기 → `outbox/res_latest.json`
- 받는 즉시 `status:"running"`, 끝나면 `"ok"` 또는 `"error"`로 갱신됩니다. 다른 명령이 실행 중이면 `"queued"`, 일시정지 상태면 `"paused"`.
- **`id`가 내가 보낸 id와 같은지 먼저 확인하세요.**
- 주요 필드: `status`, `error`, `message`, `text_summary`(이미지/오디오를 못 열어도 읽을 수 있는 요약), `data`, `shot_path`, `audio_path`, `log_path`, `result_path`
- 모든 결과는 `outbox/results/YYYYMMDD_HHMMSS_<session>_<id>_<action>.json`에도 보관됩니다. 덮어써진 결과는 `get_result`로 다시 볼 수 있습니다.
- 실행 중 출력은 `outbox/live.log`에 실시간으로 추가됩니다(백그라운드 작업 줄은 `[job_id]` 접두어).
- 브리지 생존 확인: `outbox/status.json` (15초마다 갱신).

## 3. action 목록
| action | 주요 params |
|---|---|
| `ping` | – |
| `run_shell` | `command`, `cwd`, `shell`(`powershell`·`cmd`·`pwsh`), `timeout`(기본 60, 최대 600) |
| `start_job` | `command`, `cwd`, `shell`, `job_id`(선택), `auto_shot_sec`(선택, 3초 이상), `timeout`(선택) |
| `job_status` | `job_id`(생략 시 최근 작업), `tail_lines`(기본 100) |
| `stop_job` / `list_jobs` | `job_id` / – |
| `list_windows` | `include_untitled` |
| `screenshot` | (없으면 전체 화면) `window_title`·`process`·`hwnd`, `background`(true면 PrintWindow), `max_width` |
| `ui_tree` | `window_title`/`hwnd`(생략 시 활성 창), `max_depth`(기본 4), `max_nodes`, `patterns` |
| `ui_action` | `window_title`/`hwnd`, 대상: `path`(ui_tree의 path) 또는 `name`/`automation_id`/`control_type`(+`index`, `exact`), `op`: `invoke`·`set_text`·`focus`·`toggle`·`select`·`expand`·`collapse`·`get`, `text`, `allow_click` |
| `mouse_click` | `x`, `y`, `button`, `double`, `window_title`+`relative`, `method`(`real`·`post`), `restore_cursor` |
| `type_text` | `text`, `window_title`(포커스 이동), `method`(`auto`·`paste`·`unicode`), `press_enter` |
| `hotkey` | `keys`(예: `"ctrl+shift+s"`), `window_title`, `repeat` |
| `open_url` | `url` |
| `launch_app` | `path`(예: `"notepad"`), `args`, `cwd`, `wait_window` |
| `close_app` | `window_title`·`hwnd`·`pid`·`name`, `force`(보호 앱 우회), `kill`(창이 안 닫히면 강제 종료), `all`, `wait_sec` |
| `restore_last_app` | `index`(기본 0 = 가장 최근) |
| `audio_capture` | `duration`(기본 4초, 최대 60) → `data.audio_text`에 파형·대역·상태 추정 |
| `wait` | `seconds` / `window_title`+`until`(`appear`·`disappear`) / `job_id`, `timeout` |
| `get_result` | `result_id` |
| `cancel` | – (실행 중인 명령 취소) |
| `mouse_move` | `x`, `y`, `duration`, `window_title`+`relative` |
| `mouse_drag` | `from_x`, `from_y`, `to_x`, `to_y`, `button`, `duration` |
| `mouse_scroll` | `amount`(+위/−아래), `direction`(`vertical`·`horizontal`), `x`, `y` |
| `key_press` | `key`, `mode`(`press`·`down`·`up`), `repeat`, `interval`, `window_title` |
| `window_control` | `op`: `minimize`·`maximize`·`restore`·`focus`·`move_resize`(`x`,`y`,`width`,`height`)·`set_topmost`(`on`)·`list_monitors`·`list_explorer`·`close_explorer_window`(`path`/`window_title`) |
| `clipboard` | `op`: `get`·`set`(`text`)·`set_files`(`files`)·`clear` |
| `file_ops` | `op`: `list`·`info`·`mkdir`·`copy`·`move`·`rename`·`zip`·`unzip`·`reveal`·`trash`·`delete`(+`permanent:true`) |
| `system_info` | `sections`(os·cpu·memory·disks·battery·network·processes), `top` |
| `system_control` | `op`: `volume_*`·`mute`·`unmute`·`brightness_get/set`·`notify`·`service_list`·`task_list`·`reg_query` (변경: `service_start/stop/restart`·`task_run`·`reg_set`·`reg_delete_value` — 환경설정에서 허용 시) |
| `screen_record` | `duration`, `fps`, `monitor`, `window_title`, `max_width` → mp4 + 키프레임 합본 |
| `screen_ocr` | (전체) / `region`[l,t,r,b] / `window_title`(+`background`) / `image_path`, `lang` |

`ping`, `job_status`, `list_jobs`, `stop_job`, `list_windows`, `get_result`, `cancel`은 다른 명령이 실행 중이어도 즉시 처리됩니다.
나머지는 받은 순서대로 하나씩 실행합니다.

## 4. 안전장치
- 사용자가 **Ctrl+Alt+Shift+Backspace**(환경설정에서 변경 가능)를 누르거나 GUI 조작 중 마우스를 크게 움직이면 진행 작업과 대기열을 즉시 멈추고 `error:"stopped_by_user"`를 기록합니다 (`outbox/status.json` 의 `last_stop` 에도 기록, v1 의 `interrupted_by_user` 대체). GUI 조작 중에는 화면 상단에 안내 배너가 뜹니다.
- 환경설정(`config.json`)의 블랙/화이트리스트·액션 차단·위험 명령 패턴에 걸리면 `error:"blocked_by_policy"` 가 됩니다.
- `close_app`은 종료 전에 exe·cmdline·cwd·창 제목을 `logs/recovery.json`에 기록합니다. `restore_last_app`으로 다시 실행할 수 있습니다.
- 시스템 핵심 프로세스와 환경설정의 차단(보호) 앱은 `force:true` 없이 종료되지 않습니다. 브리지 자신은 항상 보호됩니다.
