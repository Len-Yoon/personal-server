# N100 원격 개발 환경 운영 절차

## 문서 정보

| 항목 | 내용 |
|---|---|
| 문서명 | N100 원격 개발 환경 운영 절차 |
| 작성일 | 2026-09-04 |
| 기준 자료 | `scripts/n100-remote-dev.sh`, `scripts/n100-remote-dev-remote.sh` |
| 목적 | Windows 노트북에서 개발하고 N100의 운영 환경을 구분함 |
| 비고 | 서버 기동·스케줄러·K3s·Compose·Caddy·터널 변경은 범위에서 제외함 |

## 현재 개발 환경

Windows 11 노트북의 Ubuntu WSL에서 작업합니다. 아래 명령은 PowerShell에서 시작해 첫 줄 이후 Ubuntu 셸에서 실행합니다.

```sh
wsl.exe
cd ~/projects/personal-server
git status -sb
gh auth status
explorer.exe .
```

탐색기에서 열린 위치가 현재 개발 저장소입니다. 이전을 위해 받은 압축 파일이나 N100 운영 폴더에서 개발하지 않습니다. 편집기는 WSL에 연결하고 서비스별 의존성과 검사는 저장소 루트에서 `python3 tests/run_service_tests.py`로 확인합니다. GitHub 인증 상태와 출력은 외부에 공유하지 않습니다.

N100 연결 확인이 필요할 때만 WSL에서 `ssh n100-codex 'wsl.exe -e date -u'`로 원격 UTC 시각을 확인합니다. 노트북을 절전해도 N100의 서비스와 Google Drive 정기 백업은 계속됩니다. 이전 Mac의 복구 실습 기록만으로 현재 별도 사본과 키의 보관 여부를 판단할 수 없습니다.

### N100 SSH 자동 인증

현재 개발 노트북은 Windows 사용자별 DPAPI로 보호한 키 암호를 사용합니다. WSL 전용 에이전트의 키 유효 시간은 8시간입니다. 에이전트가 비면 다음 N100 접속 때 자동으로 불러옵니다. 같은 Windows 사용자로 실행되는 프로그램도 이 인증을 사용할 수 있습니다. Windows 계정이나 장치를 바꾸면 해당 장치에서 등록 상태를 다시 확인합니다. 운영 배포 승인은 SSH 인증과 별도로 받습니다.

## 기존 Mac 전용 원격 실행 절차

아래는 과거 Mac 제어 환경의 참고 절차입니다. 현재 노트북을 설정하기 위해 키를 새로 등록하거나 아래 원격 실행기를 시작할 필요는 없습니다.

Mac 제어 명령은 SSH alias `n100-codex`를 사용함. 직접 IP를 지정하면 SSH config의 alias 설정이 적용되지 않을 수 있으므로 기본 alias를 유지함. SSH는 지정 개인키만 시도하며, 개인키와 공개키 경로의 심볼릭 링크는 허용하지 않음.

원격 실행기는 WSL의 고정 tmux 세션 `personal-server-codex-dev`에서 동작함. 작업 시작 시 전용 WSL worktree를 생성하며, 기존 worktree는 clean 상태이고 이전 상태 기록이 `completed`일 때만 재사용함. 상태 기록이 없거나 실행 중·비정상 상태이면 재사용하지 않음. 원본 `/mnt/c/personal-server`의 dirty source tree는 수정하지 않음.

## 사전 조건 및 최초 등록

### 1. Mac SSH 상태 확인

```bash
test -f ~/.ssh/id_ed25519_n100
ssh -i ~/.ssh/id_ed25519_n100 -o BatchMode=yes -o PasswordAuthentication=no n100-codex true
```

위 연결이 성공하면 기존 인증을 사용함. 실패하거나 키가 없는 경우에만 다음 명령으로 공개키를 생성·표시함.

```bash
bash scripts/n100-remote-dev.sh keygen
```

Windows에서 최초 1회만 관리자 PowerShell로 공개키를 `%ProgramData%\ssh\administrators_authorized_keys`에 등록함. `keygen`이 출력한 공개키를 사용하며, 개인키·비밀번호·토큰을 파일이나 로그에 복사하지 않음. 이미 인증되는 현재 환경에서는 이 등록 절차를 반복하지 않음.

### 2. 연결 사전점검

저장소 루트에서 실행함.

```bash
bash scripts/n100-remote-dev.sh preflight
```

`n100_remote_dev=PASS`를 확인한 뒤 작업을 시작함. SSH, WSL, 저장소, Git, tmux, Codex 및 GitHub 인증 상태 중 하나라도 확인되지 않으면 작업을 시작하지 않음.

## 작업 실행 및 확인

작업 지시문은 Mac에 있는 일반 파일의 절대 경로로 전달함. 파일은 64 KiB 이하이어야 함.

```bash
bash scripts/n100-remote-dev.sh start --task-file /absolute/path/task.txt
bash scripts/n100-remote-dev.sh status
bash scripts/n100-remote-dev.sh logs
```

원격 상태·로그는 WSL의 `~/.local/state/personal-server/n100-dev`에 유지됨. 실행 작업은 `~/.local/share/personal-server/n100-dev-worktree`에서 수행되며, 전용 worktree가 없을 때 `main` 기준으로 생성됨. 기존 전용 worktree가 dirty하거나 다른 저장소에 연결되어 있거나 이전 상태가 `completed`가 아니면 새 작업을 시작하지 않음.

작업이 정상 종료된 뒤에도 `status`와 `logs`로 종료 코드와 최근 로그를 확인할 수 있음. 작업을 중단해야 할 때만 고정 tmux 세션을 종료함.

```bash
bash scripts/n100-remote-dev.sh stop
```

`stop`은 `personal-server-codex-dev` tmux 세션만 종료하며 원격 파일, 컨테이너, Kubernetes 리소스, Windows 서비스에는 영향을 주지 않음.

## 안전 경계

- Codex 작업은 로컬 변경·테스트·커밋까지만 허용함. push, pull request 생성, merge, deploy는 수행하지 않으며 필요한 경우 사용자 승인 필요함.
- 서버 기동, scheduler, K3s, Compose, Caddy, tunnel 리소스는 변경하지 않음.
- 실행기는 `password`, `token`, `secret`, `api key`의 할당 형태와 PEM 개인키 헤더가 포함된 작업 지시문을 영구 작업 파일로 저장하기 전에 거부함. 이 검사는 제한된 패턴 검사이므로 sudo 비밀번호, rclone 설정·비밀번호, GitHub 또는 Codex 비밀번호·토큰을 포함한 비밀값을 작업 지시문에 넣으면 안 됨.
- tmux 실행 환경의 일반 `git push`는 `origin` push URL을 존재하지 않는 로컬 경로로 덮어써 기존 origin을 사용하지 못하게 함. `gh`는 새로 생성한 0700 전용 설정 디렉터리를 사용하므로 기존 사용자 설정에 저장된 인증을 사용하지 않음. Codex 실행에는 `--sandbox workspace-write`와 `sandbox_workspace_write.network_access=false`를 함께 적용하여 모델이 실행하는 workspace 명령의 네트워크 접근을 제한함. Codex 클라이언트의 모델 세션 연결은 유지됨.
- runner는 0700 상태 hooks 경로의 local pre-commit gate를 적용함. staged 파일명은 NUL 구분으로 검사하며 `caddy/*`, `docker-compose.yml`, `docker-compose.n100.yml`, `scripts/deploy-n100.sh`, `scripts/windows-bootstrap.sh`, `scripts/windows-bootstrap.ps1`, `scripts/verify-n100-deployment-health.sh`, `scripts/maintenance.py`, `crawler-worker/app/services/news_scheduler.py`의 커밋을 거부함. 그 밖의 경로는 이 gate에서 허용됨.
- 위 조치는 일반 CLI 경로와 모델 실행 명령의 실수 방지용 방어 심화 조치임. pre-commit gate는 생성된 runner 환경의 로컬 commit gate이며, 프롬프트의 금지 지시와 사용자의 운영 권한 경계는 정책 통제임. 직접 호스트 제어 권한을 가진 의도적인 악의적 행위자에 대한 방어로 간주하지 않음.
- `status`는 상태 정보만 표시함. `logs`는 Codex 표준출력의 마지막 200줄을 그대로 표시하므로, 작업 지시문이나 실행 출력에 비밀값을 넣지 말고 로그를 외부에 붙여넣지 않음.

## Mac 절전 또는 SSH 끊김 후 복구

SSH 연결이 끊겨도 원격 tmux 작업은 계속 실행됨. Mac이 깨어난 뒤 저장소 루트에서 다음 순서로 재접속함.

```bash
bash scripts/n100-remote-dev.sh preflight
bash scripts/n100-remote-dev.sh status
bash scripts/n100-remote-dev.sh logs
```

`preflight`가 실패하면 네트워크·SSH alias·N100 전원 상태를 확인한 뒤 다시 실행함. `status`가 `session=active`이면 기존 작업을 중복 시작하지 않음. 세션이 inactive이면 상태 파일의 종료 코드와 로그 마지막 부분을 확인하고, 필요한 경우 새 절대 경로 작업 파일로 `start`를 다시 수행함.

## 확인 필요 사항

- Windows 관리자 키 등록이 필요한지 여부는 `n100-codex` alias의 BatchMode SSH 연결 결과로 확인함.
- N100이 절전·재부팅되어 WSL 자체가 종료된 경우에는 SSH 재연결만으로 작업이 복구되지 않을 수 있음. `preflight` 결과와 `status`를 기준으로 재실행 여부를 판단함.

## 후속 조치

작업 완료 후 `status`·`logs`로 결과를 확인하고, 변경사항의 push·PR·merge·deploy는 사용자 승인 후 별도 절차로 수행함.
