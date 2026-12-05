# N100 GitHub 자동배포 안내

## 현재 운영과 자동배포 상태

현재 N100은 Windows·WSL에서 Docker Compose와 K3s를 운영함. Hyper-V VM A/B는 [이전 운영 검증 기록](n100-vm-operations.md)이며, 현행 구성과 재구축은 [N100 재구축 런북](20261203_N100_재구축_런북.md)을 따름.

2026-12-05 GitHub에서 `Deploy N100` workflow가 수동 비활성 상태(`disabled_manually`)임을 확인함. 현재 PR 병합과 `main` CI 성공으로 N100 배포가 시작되지 않음. 운영 변경은 대상·절차를 별도로 승인받아 적용하며 아래 자동배포 흐름은 workflow를 활성화했을 때의 동작임. [Deploy N100 실행 기록](https://github.com/Len-Yoon/personal-server/actions/workflows/deploy-n100.yml)

> 서비스·도메인·환경변수의 최신 기준은 [운영 참조](operations-reference.md)를 우선함. 이 문서는 N100 self-hosted runner 배포 절차와 장애 대응만 다룸.

## 자동배포가 활성화된 경우

N100 자체에 GitHub Actions self-hosted runner를 설치합니다. 기능 브랜치 PR을 병합해 `main`이 변경되면 CI가 실행됩니다. `main` push로 시작한 자동 배포 workflow는 해당 push의 정확한 `github.sha` CI가 성공할 때까지 GitHub API로 대기합니다. 성공한 경우에만 push의 정확한 `before`→`github.sha` 전체 변경을 분류하고, 안전 범위에 해당하는 변경만 N100에서 `scripts/deploy-n100-safe.sh`로 배포합니다.

이 자동 배포는 revision 고정 방식임. 배포 중 원격 `main`의 더 최신 커밋으로 바꾸지 않으며, 기존의 수동 배포 스크립트 `scripts/deploy-n100.sh`도 수정하거나 호출하지 않음.

N100은 Windows self-hosted runner가 로컬에서 배포를 실행하므로 GitHub-hosted runner의 SSH 접근, 포트포워딩, 배포용 개인키가 필요하지 않음.

## Runner 최초 등록

저장소의 GitHub 화면에서 다음 메뉴로 이동합니다.

```text
Settings → Actions → Runners → New self-hosted runner → Windows → x64
```

N100의 관리자 PowerShell에서 Runner를 `C:\actions-runner`에 설치한 뒤, GitHub가 표시하는 일회성 토큰으로 등록합니다.

```powershell
cd C:\actions-runner
.\config.cmd --url https://github.com/Len-Yoon/personal-server --token <새로 발급한 토큰>
```

등록 질문에는 Runner 이름을 `N100`으로 지정하고, 작업 폴더는 기본값 `_work`를 사용합니다. 서비스 설치 질문에는 `Y`를 선택합니다. GitHub Runner 서비스가 `Running`이고 시작 유형이 `Automatic`인지 확인합니다.

WSL2 배포를 사용하는 경우 Runner Windows 서비스의 로그온 계정은 WSL 배포판을 설치한 Windows 사용자(`.\window`)로 설정해야 합니다. `NETWORK SERVICE` 계정은 해당 사용자의 WSL 배포판이나 Docker 소켓을 사용할 수 없습니다.

Runner 토큰은 채팅, 저장소, 문서에 기록하지 않습니다. 토큰이 노출되면 GitHub에서 즉시 새 토큰을 발급합니다.

## N100 전제조건

`C:\personal-server`에 다음 항목이 있어야 합니다.

```text
C:\personal-server\.git
C:\personal-server\.env
C:\personal-server\data
C:\personal-server\docker-compose.yml
C:\personal-server\docker-compose.n100.yml
```

또한 N100에서 WSL2와 Docker가 다음처럼 동작해야 합니다.

```powershell
Get-Command docker
wsl -l -v
wsl.exe -d Ubuntu-24.04 -- bash -lc "docker version && docker compose version"
```

Runner Windows 서비스도 WSL2를 설치한 Windows 사용자 계정으로 실행해야 합니다.
`services.msc`에서 해당 Runner 서비스의 `로그온` 계정은 WSL 배포판을 설치한 Windows
사용자로 설정합니다. 계정에 Windows 로그인 비밀번호가 없으면 서비스가 로그온 오류
1069로 시작하지 않을 수 있습니다.

운영 `.env`와 `data`는 GitHub에 올리지 않습니다. `.env`의 외부 보관은 승인된 암호화 설정 사본으로 관리하고, 서비스 데이터는 각 백업·복원 절차를 따릅니다.

## 자동배포 흐름

`.github/workflows/deploy-n100.yml`은 `main` push로 시작합니다. 기본 변경 경로는 기능 브랜치 PR 병합이며, 긴급 복구를 제외한 `main` 직접 push는 사용하지 않음. 배포 workflow는 해당 push의 CI 성공을 GitHub API에서 확인하기 전까지 N100 runner를 할당하지 않음.

```yaml
runs-on: [self-hosted, Windows, X64]
```

1. 개발 PC에서 기능 브랜치를 push하고 PR CI·Agent Review를 통과시킨 뒤 `main`에 병합합니다. 일반 개발의 저장소 반영 승인은 유지하며, 운영 자동배포가 발생하면 병합 직전에 배포 승인을 확인합니다. `main` CI가 실패하거나 취소되면 N100에 배포하지 않습니다.
2. 변경 분류 job은 push event의 정확한 `before` SHA와 `github.sha`를 사용합니다. `before` SHA가 없거나 초기화 값이면 fail-closed로 중단합니다. GitHub API는 정확히 `github.sha`와 일치하는 `CI` push run을 최대 10분 대기하고, 성공하지 않으면 중단합니다. CI 성공 후 `before`부터 `github.sha`까지 전체 변경 경로를 GitHub-hosted runner에서 검사합니다. 이 job이 먼저 실행되므로 차단 변경은 N100 runner를 사용하지 않음.
3. 문서만 변경된 경우에는 `skip`으로 끝납니다. 허용 서비스 코드만 변경된 경우에는 해당 서비스 이름만 선택됩니다. 허용 범위와 차단 범위가 섞이면 `blocked`로 성공적으로 배포 생략하며, N100 runner를 할당하지 않음.
4. `deploy`일 때에만 N100 Runner가 `N100_SAFE_DEPLOY_SHA`와 선택된 서비스 목록을 WSL에 전달합니다.
5. `scripts/deploy-n100-safe.sh`는 정확히 CI가 성공한 해당 SHA가 `origin/main`의 조상인지 확인합니다. 최신 main과 다르면 해당 SHA부터 최신 main까지의 전체 변경을 같은 SHA의 분류기로 재검사합니다. 문서 변경은 기존 대상을 유지하고, 후속 변경 서비스는 원래 대상에서 차감만 합니다. 보호·불명 경로 또는 유효하지 않은 diff는 배포 전에 차단합니다. 대상이 전부 대체됐으면 `reason=superseded`로 저장 상태 변경 없이 생략합니다. 남은 서비스는 최신 main과 빌드 입력이 같으며, 검증되지 않은 최신 소스로 바꾸지 않고 원래 SHA를 배포합니다. `git checkout`과 `git reset --hard`는 사용하지 않음.
6. 배포할 revision의 선택 서비스 소스(`Dockerfile`, `requirements.txt`, `app/`)만 `git archive`로 runner 전용 release 디렉터리에 추출합니다. 임시 Compose override는 해당 release를 build context로만 사용하며 runtime `/app` source bind mount는 만들지 않습니다. 운영 작업공간의 Compose 파일·`.env`·`data`와 기존 데이터·로그 mount는 그대로 유지합니다.
7. 선택한 서비스의 Compose 설정, 컨테이너 health, loopback `/health`가 최대 90초 동안 모두 정상인지 확인합니다.
8. health 확인이 성공하면 그 SHA를 마지막 정상 revision으로 기록합니다. 기존 정상 기록은 배포 전에 형식·조상을 검증하며, 늦게 실행된 이전 SHA는 더 새로운 정상 기록을 과거로 되돌리지 않습니다.
9. 최초 요청이 `car-care-worker` 한 개이면 build 전 실행 중인 healthy 컨테이너 ID와 실제 immutable image ID를 확인하고, stop 직전 같은 컨테이너·이미지인지 다시 확인합니다. build한 target도 image ID로 고정하며, 실패 시 target writer 중지를 확인한 뒤 배포 직전의 실제 이미지를 `pull_policy: never`, `--no-build --no-deps`로 복구합니다. 전역 정상 revision의 다른 차량 코드를 재빌드하지 않으며, 복구 health가 성공해도 목표 배포는 실패로 반환하고 정상 revision을 전진시키지 않습니다. API 상태가 불확실하거나 다른 이미지가 실행 중이면 추가 교체를 중단합니다.
10. 다른 서비스 또는 혼합 요청은 기존 방식대로 새 revision의 health가 실패하고 직전 정상 revision이 있으면 그 revision의 독립 release 디렉터리로 한 번만 배포·health 확인하여 복구합니다. 복구까지 실패하면 workflow는 실패로 끝남.

배포 job은 `cancel-in-progress: false`, `queue: max`로 직렬 처리하며 최대 100개 pending 실행을 보존합니다. 한도를 넘는 실행·사용자 취소·실패한 CI의 변경을 자동 회수하는 기능은 아닙니다. exact SHA의 CI가 실패하면 후속 문서 CI 성공으로 대신하지 않습니다. 전역 정상 revision은 서비스별 실제 이미지 원장의 대체물이 아니므로 복수 Compose 서비스의 정확한 rollback 기준 분리는 별도 개선 항목입니다.

### 자동 배포 허용 서비스

- `crawler-worker`
- `youtube-memo`
- `book-memo`
- `car-care-worker`

`crawler-worker`, `youtube-memo`, `book-memo`는 변경 분류 대상이지만, root 소유 runtime state marker가 `k3s`인 현재 운영 상태에서는 Compose 안전 배포가 `safe_cd_skip_k3s_service`로 생략함. 이 세 서비스의 이미지 반입·PVC·Caddy 공개 경로 변경은 자동 배포가 아닌 별도 승인 운영 절차로 수행함.

### 자동 배포 제외

다음 변경은 1차 CD에서 자동 적용하지 않음. 하나라도 포함되면 Actions의 변경 분류 job이 차단함.

- Portal, Caddy, system-agent, homeops-executor
- K3s, Secret, PVC, `data/`, credential 및 `.env`
- backup 및 scheduler
- 서버 bootstrap, Docker Compose 공통 설정, 배포·운영 스크립트의 그 밖의 경로

Portal과 K3s의 전환·배포는 이 workflow의 대상이 아님. 별도의 승인된 운영 절차로 진행 필요.

Telegram 알림도 1차 CD 범위에서 제외됨. 자동 배포 결과와 차단·복구 판단은 GitHub Actions 단계와 로그가 운영 신호임. Telegram 연동은 별도 설계·검토 후 진행 필요.

## 확인과 장애 대응

GitHub 저장소의 `Actions → Deploy N100`에서 실행 결과를 확인합니다. 배포 생략 또는 실패 지점은 job 로그의 다음 값을 기준으로 확인함.

| 화면 표시 | 의미 | 조치 |
|---|---|---|
| `action=blocked` | 자동 배포 제외 경로가 함께 변경되어 성공적으로 배포 생략됨 | N100에는 적용하지 말고 별도 운영 절차와 검토로 처리 필요 |
| `safe_cd_stage=preflight` | SHA, 서비스 목록 또는 N100 작업공간 사전조건을 확인하지 못함 | Actions 로그와 N100 Runner 상태 확인 필요 |
| `safe_cd_stage=deploy` | 선택 서비스의 Compose 배포가 실패함 | N100 Compose 상태와 해당 서비스 로그 확인 필요 |
| `safe_cd_stage=health` | 컨테이너 또는 loopback health 확인이 실패함 | 해당 서비스의 health endpoint 및 로그 확인 필요 |
| `safe_cd_stage=rollback` | 새 revision 실패 후 차량 단독 요청은 실제 직전 이미지, 다른 요청은 직전 정상 revision 복구를 시도함 | 복구 성공 여부를 확인하고 실패 시 수동 복구 필요 |

N100에서 Runner가 `Offline`이면 `services.msc`에서 저장소에 연결된 Actions Runner 서비스를 확인합니다.

Docker 또는 배포 실패 시 N100에서 다음 명령을 실행합니다.

```powershell
wsl.exe -d Ubuntu-24.04 -- bash -lc "cd /mnt/c/personal-server && docker compose -f docker-compose.yml -f docker-compose.n100.yml ps"
wsl.exe -d Ubuntu-24.04 -- bash -lc "cd /mnt/c/personal-server && docker compose -f docker-compose.yml -f docker-compose.n100.yml logs --tail=100"
```

Windows 작업 스케줄러 설정은 이 workflow와 별개로 유지됩니다. HomeOps 정기 점검, backup 및 scheduler는 이 workflow가 변경하지 않음.

### 백업 자격 증명

N100 PVC 백업용 rclone 자격 증명 등록은 별도의 일회성 수동 작업임. 입력값은 화면·로그·Git에 남기지 않으며, 등록 과정과 실행 과정에서 마스킹되어야 함. 이 자동 배포 workflow는 자격 증명을 읽거나 등록하지 않음.

자동 배포 제외 대상 또는 긴급 수동 배포가 필요할 때는 대상·동작이 승인된 운영 절차를 사용함. 기존 수동 Compose 배포 도구는 소스를 가져오거나 덮어쓰지 않음. 먼저 운영자가 정확한 커밋의 CI 성공·배포 승인·작업공간·hook을 확인하고 검증된 fast-forward 동기화를 별도로 완료해야 함. 아래 `승인된_40자리_커밋`은 그 커밋으로 대체함.

```powershell
wsl.exe -d Ubuntu-24.04 -- bash -lc "cd /mnt/c/personal-server && bash ./scripts/deploy-n100.sh /mnt/c/personal-server 승인된_40자리_커밋"
```

도구는 해당 checkout의 실행기인지, `main`·`HEAD`·로컬 `origin/main`이 지정 커밋과 일치하는지, 추적·미추적 변경이 없는지 확인한 뒤 Docker에 접근함. 조건 불충족 시 파일과 서비스는 그대로 두고 중단함. 로컬 remote-tracking ref 대조는 원격 최신성이나 CI 성공을 증명하지 않으며, 운영자의 사전 확인을 대체하지 않음. 기존 K3s writer 제외·인증 공급·Caddy 경계는 유지함.

## 관련 파일

- `.github/workflows/ci.yml`: pull request와 main/master push의 단위 테스트
- `.github/workflows/deploy-n100.yml`: main push의 정확한 CI 성공 확인 후 safe scope 분류와 N100 self-hosted 배포
- `scripts/classify-n100-safe-deployment.py`: CI revision의 허용·차단·건너뜀 분류
- `scripts/deploy-n100-safe.sh`: revision 고정 배포, health 및 직전 정상 revision 1회 복구
- `scripts/verify-n100-safe-deployment-health.sh`: 선택된 허용 서비스의 health 확인
- `scripts/deploy-n100.sh`: 자동 배포와 별개인 기존 수동 Compose 배포 진입점
