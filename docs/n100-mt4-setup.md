# N100 Windows·WSL2 운영 환경

## 현재 구성

N100의 단일 Windows·WSL 구성을 사용함. 이전 Hyper-V VM A/B 절차는 [VM 운영 이력](n100-vm-operations.md)에 보관함. 새 장비에는 [N100 재구축 런북](20261203_N100_재구축_런북.md)을 사용함.

| 항목 | 기준 |
|---|---|
| 호스트 | Windows N100, Ubuntu-24.04 WSL2 |
| 저장소 | `C:\personal-server` / WSL `/mnt/c/personal-server` |
| K3s | Portal·뉴스·책·유튜브·거래 결과지와 거래 수집 감시 |
| Docker Compose | Caddy, 차량관리, System Agent, HomeOps 실행기와 소켓 프록시 |
| 공개 경로 | Cloudflare Tunnel → Caddy → K3s. 차량 OAuth 콜백은 별도 비공개 upstream |
| MT4 | Windows 로그인 세션에서 실행. 청산 CSV는 K3s 예약 업로더가 내부 거래 서비스로 전달 |
| 모니터링 | K3s Prometheus·Grafana·Telegram SRE relay |

## 재부팅 뒤 자동 시작

`PersonalServer-WSL-KeepAlive`와 `personal-server-autostart`는 `BootTrigger`와 `Password` LogonType으로 등록함. 따라서 Windows 로그인 없이 부팅 시 KeepAlive가 WSL을 유지하고, WSL이 유지되면 사용자 `cloudflared-personal-server.service`, K3s, Docker Compose가 실행 상태를 유지함.

`MT4-LaunchAtLogon`은 `LogonTrigger`와 `Interactive` LogonType으로 등록함. Windows 로그인 세션이 열리면 MT4가 기동함. MT4 프로그램 실행, 자동매매 활성 상태, 수집기 갱신은 각각 확인함.

`windows-bootstrap.ps1 -InstallTask` 실행 시 웹 스택용 작업의 Task Scheduler 암호는 운영자가 N100 콘솔에서 직접 입력함. 계정 암호는 Git·문서·로그·명령 출력·환경 변수에 평문으로 저장하거나 출력하지 않음.

Windows PowerShell에서 확인함.

```powershell
Get-ScheduledTask -TaskName 'PersonalServer-WSL-KeepAlive', 'personal-server-autostart', 'MT4-LaunchAtLogon' |
    Select-Object TaskName, State
wsl -l -v
```

웹 스택 정상 기준은 KeepAlive와 Supervisor 작업 및 `Ubuntu-24.04`가 `Running`임. MT4는 로그인 후 프로그램 실행과 거래 결과지의 원본·서버 반영 시각을 확인함. 기존 EA의 실거래 상태는 운영자가 확인함.

## MT4 읽기 전용 감시

[MT4 감시 스크립트](../scripts/windows-mt4-watchdog.ps1)는 Windows Daemon에서 실행하도록 설계했다. 다음 명령으로 알림을 보내지 않고 세 항목의 판정만 확인할 수 있다. N100 적용 전에는 실제 설치 경로와 로그 형식이 일치하는지 확인해야 한다.

```powershell
. .\scripts\windows-mt4-watchdog.ps1
Get-Mt4Observation
```

| 항목 | 판정 기준 |
|---|---|
| `process` | `terminal.exe`가 없으면 미실행이다. `MT4-LaunchAtLogon`이 직접 실행하는 경로를 우선 대조한다. 래퍼 실행 시 단일 프로세스와 설치 경로가 일치하는 단일 프로필이 필요하다. 로그인 전에도 미실행 알림이 올 수 있다. |
| `broker` | 터미널 저널의 영문 연결 끊김·로그인 실패와 명시적 접속 기록 중 마지막 기록을 사용한다. 여러 계정의 기록이 섞이면 판정을 보류한다. |
| `trading` | 터미널의 영문 `Automated trading disabled` 또는 `Automated trading enabled` 기록을 사용한다. 개별 EA의 주문 가능 여부와 실거래 여부는 운영자가 확인한다. |

동일 Windows 사용자 프로필의 `MetaQuotes/Terminal` 아래에서 `origin.txt`로 설치 경로를 대조한다. 호스트 현지 시각(KST 설정 기준) 당일 `logs/YYYYMMDD.log` 끝 500줄에서 현재 프로세스 시작 이후 최근 15분의 기록만 읽는다. 로그가 없거나 해석할 수 없는 언어·형식이면 해당 항목은 `unknown`이다. 연결 및 자동매매의 `up`·`down`은 최근 이벤트를 뜻하며, 로그가 조용한 기간이나 자정 직후에는 확인이 제한된다.

같은 항목의 `down`이 2회 연속이면 기존 Windows 자격 증명으로 Telegram에 고정 문구를 보낸다. 전송 성공 뒤 `up`이 2회 연속일 때만 정상 전환을 알린다. 같은 로그가 두 점검에 쓰일 수 있다. 전송 실패 시 판정이 유지되면 다음 점검에서 재시도하며, `unknown`은 복구로 처리하지 않는다. 중복 억제는 Daemon 메모리에서만 유지되므로 재시작 후 다시 알리거나 이전 장애의 정상 전환 알림을 놓칠 수 있다. 원문과 계정 정보는 전송·저장하지 않는다. MT4 실행·재시작, 주문, 자동매매 설정 변경은 수행하지 않는다.

## 제한형 자동복구

`personal-server-autostart` 작업은 Windows 시작 시 `-Supervisor`를 실행함. Supervisor는 중복 실행을 잠금으로 막고 기존 KeepAlive 예약 작업이 `Ready` 상태이면 복구 시도 한도 안에서 시작을 먼저 요청함. WSL의 Docker 응답이 확인되면 스택을 기동하고 Caddy의 로컬 HTTPS Portal 경로가 HTTP 200을 반환하면 Tunnel을 시작함. Docker·스택·Caddy 준비 시점을 복구 이벤트에 기록함. 각 준비 확인은 5초 간격으로 최대 120초 동안 재시도하며 이미 시작된 단일 확인에는 기존 명령 타임아웃이 적용됨. 준비가 끝나지 않으면 초기 기동을 중단하고 기존 복구 점검을 수행함. 이후 `-Daemon` 자식을 하나만 시작함. Daemon은 3분 간격으로 상태를 점검함. Daemon이 비정상 종료되면 Supervisor가 15초 뒤 새 Daemon을 시작하며, 60초 안에 3회 연속 종료되면 60초 backoff 뒤 다시 시도함. Daemon도 별도 잠금으로 중복·레거시 직접 실행을 막음. 2회 연속 health 실패 시 구성요소별 승인된 복구를 시도하고, 핵심 복구가 3회 연속 실패한 경우에만 긴급 재부팅 승격을 검토함. 긴급 재부팅은 Tunnel·Portal·NodePort 단독 장애에 사용하지 않음.

예약 작업은 무기한 실행(`ExecutionTimeLimit PT0S`)되며, Supervisor 자체가 비정상 종료하면 1분 간격으로 최대 3회 재시작함. 예약 작업의 실행 인자는 `windows-bootstrap.ps1 -Supervisor`여야 함. KeepAlive와 Supervisor는 `BootTrigger`와 `Password` LogonType으로 등록해 로그인 전에도 실행하며, Supervisor·Daemon 단일 실행 구조와 재시작 정책을 적용함.

| 대상 | 자동복구 범위 |
|---|---|
| WSL 유지 작업 | 중지된 `PersonalServer-WSL-KeepAlive` 작업 시작 |
| K3s | 실행 중이 아닐 때만 시작. 실행 중인 K3s 재시작 금지 |
| Portal | K3s가 정상이고 Portal이 비가용일 때 제한형 rollout 재시작 |
| NodePort | 상태 확인만 수행. 자동 재시작 금지 |
| Cloudflare Tunnel | 사용자 서비스 시작·재시작 허용. 호스트 긴급 재부팅은 금지 |

Tunnel은 로컬 NodePort·`cloudflared` 서비스·Tunnel 프로세스·공개 `https://len.pe.kr/health`가 모두 정상일 때만 정상으로 판정함. NodePort가 비정상이면 Tunnel 상태는 보류하며 Tunnel Telegram 알림·재기동을 하지 않음. 반대로 로컬 상태는 정상인데 공개 health만 실패하면 2회 연속 실패 기준 뒤 Tunnel 장애 알림을 전송하고 사용자 서비스를 강제 재기동함. 한 번의 실패 뒤 정상 전환은 Telegram으로 알리지 않음. 복구 시도 횟수는 상태 파일로 보존함. 상태를 저장하지 못하면 중복·무한 복구를 방지하기 위해 이후 복구를 중단함. Supervisor 초기 host metrics 기록 실패는 감시 기동을 막지 않음. Portal PVC·Secret·운영 데이터·Caddy 설정·Tunnel ingress는 자동복구 대상이 아님. Tunnel 장애 알림을 1회 전송하는 데 성공한 경우에만 자동복구 작업은 이후 정상 전환에서 복구 알림을 1회 보냄. 장애 알림 전송이 실패하면 다음 임계치 충족 점검에서 장애 알림을 재시도함. 자격증명은 `window` 계정의 Windows Credential Manager 일반 자격 증명에서만 읽으며 값은 로그·상태 파일·문서에 기록하지 않음. GitHub Actions 외부 health 점검은 독립 보완 경로이므로 같은 장애에서 메시지가 중복될 수 있음.

## 긴급 재부팅 발동·취소 기준

`PersonalServer-EmergencyReboot`는 트리거 없이 등록되며, 자동복구가 WSL 유지 작업 또는 K3s 중 하나의 대상 복구를 3회 시도한 뒤에도 해당 항목이 비정상일 때만 시작함. Windows 부팅 시점부터 20분 유예가 있으며, 발동 후 6시간 cooldown 동안 재실행하지 않음. Tunnel·Portal·NodePort 단독 장애에는 사용하지 않음.

유예 중 취소가 필요하면 Windows PowerShell에서 60초 안에 다음 명령을 실행함.

```powershell
shutdown /a
```

재부팅 검증은 Windows 로그인 없이 수행함. 부팅 후 `PersonalServer-WSL-KeepAlive`가 `Running`인지, `post_boot_check` 결과가 `passed`인지, 외부 health를 10초 간격으로 3회 호출해 모두 HTTP 200인지 순서대로 확인함. 재부팅으로 상태를 복구하지 못하면 추가 재부팅을 반복하지 않고 기존 외부 상태 알림 및 운영자 수동 대응으로 이관함.

Windows PowerShell에서 자동복구 작업 상태를 확인함.

```powershell
$taskNames = 'PersonalServer-WSL-KeepAlive', 'personal-server-autostart'
$actionContracts = @{
  'PersonalServer-WSL-KeepAlive' = 'wsl.exe|Ubuntu-24.04|while true'
  'personal-server-autostart' = 'windows-bootstrap.ps1|-Supervisor'
}
foreach ($taskName in $taskNames) {
  Get-ScheduledTask -TaskName $taskName
  $taskXml = Export-ScheduledTask -TaskName $taskName
  $taskXml | Select-String 'BootTrigger|LogonType|Password|ExecutionTimeLimit|RestartOnFailure'
  $taskXml | Select-String $actionContracts[$taskName]
}
```

정상 기준은 `PersonalServer-WSL-KeepAlive`와 `personal-server-autostart`가 모두 `Running`이고, 두 작업의 내보낸 XML에 `BootTrigger`, `LogonType`의 `Password`, `ExecutionTimeLimit` `PT0S`, `RestartOnFailure`가 모두 포함되는 것임. KeepAlive XML은 `wsl.exe`, `Ubuntu-24.04`, `while true` action 계약을, Supervisor XML은 `windows-bootstrap.ps1`과 `-Supervisor` action 계약을 각각 포함해야 함. Daemon 재기동 검증은 Supervisor를 중지하지 않고 Daemon 자식만 종료한 뒤 Supervisor PID가 유지되고 새 Daemon PID가 생성되는지 확인함. 이 검증은 사용자 승인된 점검 창에서만 수행함.

## 재부팅 뒤 상태 확인

부팅 후 상태 점검이 끝나면 Windows 감시 프로그램이 [재부팅 기록 도구](../infra/k8s/tools/windows-observation-reboots.ps1)를 `-Publish`로 호출합니다. 최근 4일간 확인한 계획 재부팅의 요청·부팅 시각만 N100의 `monitoring/slo-planned-reboots` ConfigMap에 전달합니다. 실패 시 자동복구는 계속되고 새 재부팅의 결측에는 기존 경보 기준을 적용합니다. Windows에서 인자 없이 실행하면 게시 없이 시각만 확인할 수 있습니다. [관측 결측 판정](slo-baseline.md#재기동과-결측-시각-대조)

WSL에서 실행함.

```bash
cd /mnt/c/personal-server
systemctl --user is-active cloudflared-personal-server.service
sudo k3s kubectl -n personal-server get deploy,pod,pvc
failed=0
for attempt in 1 2 3; do
  http_code="$(curl --output /dev/null --silent --show-error --write-out '%{http_code}' https://len.pe.kr/health)"
  curl_exit=$?
  printf '외부 health %s회차: HTTP %s\n' "$attempt" "$http_code"
  if [ "$curl_exit" -ne 0 ] || [ "$http_code" != "200" ]; then
    failed=1
  fi
  if [ "$attempt" -lt 3 ]; then sleep 10; fi
done
exit "$failed"
```

`recovery-events.jsonl`에서 `post_boot_check`의 `passed` 결과를 확인한 뒤 위 외부 health 3회가 모두 HTTP 200이어야 함. 각 probe는 HTTP 상태 코드를 출력하며, 전송 실패 또는 HTTP 200 이외의 코드가 하나라도 있으면 세 번째 probe까지 완료한 뒤 nonzero로 종료함. 공개 주소가 실패하면 [Cloudflare Tunnel 운영 가이드](cloudflare-tunnel.md)의 1033·502 대응 절차를 따름.

## Windows 수동 보안 업데이트 점검

Windows 데몬은 24시간마다 [설치 기록 점검 도구](../infra/k8s/tools/windows-update-age.ps1)로 로컬 System 로그에서 WindowsUpdateClient의 최근 설치 성공 이벤트 19번을 최대 2,048건 읽는다. 데몬은 별도 PowerShell 프로세스에서 조회하고 10초가 지나면 조회를 중단해 미확인으로 처리한다. 한국어·영어 Windows 10/11 누적 업데이트와 OS 빌드 번호가 붙은 월별 보안 업데이트 제목에서 KB와 설치 시각을 찾는다. .NET, Defender, 미리 보기와 일반 핫픽스는 기준일을 갱신하지 않는다. 온라인 검색·설치·재부팅을 실행하지 않으며 Windows 자동 업데이트와 MT4 설정을 그대로 유지한다.

Windows PowerShell에서 저장소 루트를 기준으로 다음 명령을 실행하면 상태 저장과 알림 없이 판정만 확인할 수 있다.

```powershell
. .\infra\k8s\tools\windows-update-age.ps1
Get-WindowsUpdateAge
```

- 마지막 설치 성공 기록에서 45일 이상 지나면 `stale`로 판정한다. 경과 일수는 UTC 기준으로 계산한다.
- 로그 보존 기간이 짧거나 읽기 오류·제목 형식 변경 등으로 판정할 수 없으면 `unknown`으로 표시한다. 두 번 연속 확인할 수 없을 때 알린다.
- 같은 문제가 지속되면 재시작 뒤에도 중복 알림을 억제한다. 전송 실패 시 다음 일일 검사에서 다시 시도한다. `recent`로 돌아오면 알림 없이 초기화한다. `data\windows-update-age.json`에 마지막 검사 시각, 연속 미확인 횟수, 마지막 알림 종류만 저장한다.

설치 기록으로 현재 적용 여부나 최신 보안 패치 충족 여부를 보장할 수 없다. 알림을 받으면 Windows 설정의 업데이트 기록에서 마지막 OS 보안 KB와 제거 여부를 대조하고, MT4 운영 일정을 고려해 수동 점검 시간을 정한다.

## 자원 확인

```bash
cd /mnt/c/personal-server
docker stats
free -h
```

Windows 전체 메모리 사용량과 Docker·WSL 사용량은 다를 수 있음. 자원 압박이 지속될 때만 서비스별 사용량과 host metrics를 함께 확인함.

## 운영 경계

- `.env`, `data/`, Kubernetes Secret, PVC 값은 Git에 올리지 않음. 구성 사본은 N100 외부에 암호화 보관하며 운영 데이터는 승인된 백업 경로로 복구함.
- Portal, K3s, Caddy, Cloudflare Tunnel은 안전 자동 배포 대상이 아님.
- N100 전원·네트워크·WSL 자체가 불가한 물리·호스트 장애는 자동복구·직접 Telegram 알림 범위 밖임.
- 자동 배포 범위와 수동 복구는 [N100 안전 자동 배포](n100-github-auto-deploy.md)를 따름.
- Mac에서 작업을 이어갈 때는 [N100 원격 개발](n100-remote-development.md)을 사용함.

## 로그인 뒤 화면 잠금 선택 사항

[등록 도구](../infra/k8s/host/lock-after-logon.ps1)는 인자 없이 실행하면 동작만 표시한다. Windows에서 MT4 작업과 같은 사용자로 실행한다. `-Install -WhatIf`로 등록 대상만 확인하고 별도 승인 후 `-Install`로 등록한다. 같은 이름의 기존 작업을 덮어쓰지 않는다.

다음 로그인 2분 뒤 해당 사용자의 대화형 세션에 잠금을 한 번 요청한다. 유휴 시간 기준이 아니므로 사용 중에도 잠길 수 있다. 등록 시 현재 세션을 잠그거나 MT4를 시작하지 않는다. 자동 로그인 직후의 노출 시간은 남는다. 잠금 해제 수단을 확인하고 다음 로그인 후 실제 잠금, MT4 연결과 EA 상태, 수집기 갱신을 각각 확인한다. 작업 종료 코드만으로 잠금 성공을 단정하지 않는다.

등록을 되돌릴 때는 작업 스케줄러에서 직접 만든 `PersonalServer-LockAfterLogon`의 사용자와 동작을 대조한 뒤 해당 작업만 해제한다. 자동 로그인과 MT4 작업은 유지한다.
