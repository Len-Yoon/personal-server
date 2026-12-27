# 공개 상태 Telegram 알림

## 목적

HetrixTools는 Portal 한 곳을 1분마다, GitHub Actions는 아래 공개 서비스 다섯 곳을 5분 간격의 예약 작업으로 점검합니다. GitHub는 HTTP 상태와 서비스 식별 정보를 검사한 뒤 기능 응답도 확인합니다. 두 외부 점검은 개발 노트북을 꺼도 계속됩니다. N100은 로컬 Tunnel 상태를 별도로 점검하고 장애와 복구를 직접 알립니다.

| 식별자 | 공개 health URL |
|---|---|
| `portal` | `https://len.pe.kr/health` |
| `news` | `https://news.len.pe.kr/health` |
| `youtube_memo` | `https://memo.len.pe.kr/health` |
| `book_memo` | `https://books.len.pe.kr/health` |
| `trades` | `https://trades.len.pe.kr/health` |

## HetrixTools Portal 감시

[Uptime Monitors](https://hetrixtools.com/dashboard/uptime-monitors/)에 로그인해 **Personal Server Portal** 행의 상태와 마지막 점검 시각을 확인합니다. **Up/Down** 열에서 장애 이력과 기간별 가동률을 확인할 수 있습니다. 비공개 보고서 링크와 연락처는 공유하지 않습니다.

| 항목 | 2026-12-25에 확인한 설정 |
|---|---|
| 대상 | Website 모니터 1개, `GET https://len.pe.kr/health` |
| 주기와 지역 | 1분마다 도쿄·싱가포르·샌프란시스코에서 점검 |
| 정상 응답 | HTTP 200, 제한 시간 10초, 리디렉션 0회, TLS 인증서와 호스트 이름 검증 |
| 상태 전환 | 시도 횟수 3회, 3개 지역 중 2곳 이상에서 판정이 일치하면 상태 변경 |
| 알림 | Telegram 연결. 장애 판정 후 추가 대기 없이 알리고 복구 시 다시 알림. 장애 지속 중 반복 알림 없음 |

확인 당시 모니터는 활성 상태로 정상 응답 중이었고 목록에 표시된 가동률은 99.9910%였습니다. 등록 후 약 9시간의 관측값이므로 월간 가동률로 사용하지 않습니다. Telegram 채널 연결까지 확인했으며 실제 단말 수신은 별도 확인이 필요합니다.

GitHub Actions 실행 기록이 오래됐다면 여기서 Portal 상태를 먼저 확인합니다. 뉴스·유튜브 메모·책 메모·거래는 [외부 헬스 체크](#외부-헬스-체크)로 따로 확인합니다. HetrixTools는 GitHub Actions의 실행 여부를 감시하지 않습니다.

## N100 대체 점검

2026-12-27 점검 당시 GitHub 예약 실행이 지연돼 N100 대체 점검이 동작했습니다. 확인한 최근 3회는 모두 실패 대상이 0곳이었습니다. N100 내부에서 검사한 결과이므로 독립된 외부 접속률로 집계하지 않습니다.

릴레이가 약 5분마다 공개 GitHub API에서 main의 최근 예약 실행 3건을 읽습니다. 마지막 성공 실행의 시작 시각이 20분을 넘거나 성공 이력을 확인할 수 없으면 N100에서 고정된 공개 주소 5곳의 상태·기능을 확인합니다. GitHub 인증이나 사이트 로그인을 사용하지 않습니다. 외부 요청에는 Telegram·Kubernetes 자격 증명을 넣지 않습니다.

- GitHub 예약 점검이 정상으로 돌아오면 대체 점검을 중단합니다. 이미 경고한 서비스는 같은 경로에서 연속 두 번 정상일 때까지 확인합니다.
- 서비스별 2회 연속 실패와 이후 2회 연속 정상 전환을 기존 Telegram으로 알립니다. GitHub 실행 지연 자체는 12시간 이상 또는 최근 성공 확인 불가 3회 연속일 때 알립니다. 조회가 가능한 상태에서 20분 이내의 정상 실행을 확인하면 해제합니다.
- 전환 기록은 기존 릴레이 상태 ConfigMap의 별도 키에 저장합니다. 전송 실패 시 다음 점검에서 재시도하고 전송 후 기록에 실패하면 중복될 수 있습니다. 응답 본문, URL 매개변수, 토큰은 기록하지 않습니다.
- N100과 네트워크를 공유하므로 정전·절전·회선 장애를 독립적으로 관측할 수 없습니다. HetrixTools의 Portal 외부 감시와 GitHub 발송 경로는 유지합니다. 자동 전환은 점검 경로에만 적용하며 이 기능은 서비스를 재시작하지 않습니다.

## 알림 기준

GitHub 정기 점검은 공개 주소 5곳의 HTTP 200과 JSON 서비스명·상태를 확인합니다. 정상 응답 뒤에는 뉴스·유튜브·책의 준비 상태, Portal 관리자 로그인 양식, 거래의 로그인 이동과 양식을 검사합니다. 로그인하거나 데이터를 수정하지 않습니다. HTTP 200인데 내용이 틀리거나 후속 검사만 실패하면 5곳 모두에서 발생해도 전체 접속 장애로 분류하지 않습니다. 실행 로그에는 서비스와 점검 단계만 남기며 응답 본문은 출력하지 않습니다.

다음 표와 장애 이슈 처리 절차는 GitHub Actions에 적용됩니다.

| 상황 | Telegram 메시지 | 중복 처리 |
|---|---|---|
| 공개 health 또는 기능 점검 일부 실패 | `[외부 장애]`와 함께 실패한 서비스 이름을 표시함 | 장애 전환 시 1회 |
| 같은 점검에서 공개 health 5곳 모두 HTTP 요청 실패 또는 200 이외 응답 | `[전체 공개 접속 장애]`를 표시함 | 일부 장애에서 전체 장애로 확대된 경우에도 1회 |
| 장애 알림 전송이 성공한 뒤 공개 health와 기능 점검 모두 성공 | `[외부 복구]` 또는 `[전체 공개 접속 복구]`를 표시함 | 복구 전환 시 1회 |

외부 상태 알림은 고정 식별자를 Portal, News Hub, YouTube Memo, Book Memo, 자동매매 결과지 등 서비스별 사용자용 이름으로 변환함. Telegram에는 내부 IP·Pod 이름·Compose 컨테이너 이름을 표시하지 않음. 장애가 이어지는 동안 실패 서비스는 대상 목록에 합쳐 보존함. 전체 장애 판단은 단일 점검의 결과를 사용함. GitHub 저장소에 열린 `[SRE] len.pe.kr 공개 상태 장애` 이슈와 Telegram 전송 성공 기록으로 상태를 보관하며 정상 복구 시 해당 이슈를 닫음. 이슈에는 실패한 고정 서비스 식별자만 기록하며 URL query, 응답 본문, Telegram 자격증명은 기록하지 않음.

Telegram Secret이 누락되었거나 Telegram 장애 메시지 전송이 실패하면 GitHub Actions는 외부 health 점검과 장애 Issue 상태 처리를 계속함. 전송이 가능한 다음 실패 점검에서 장애 메시지 전송을 다시 시도함. 성공 기록이 남기 전까지 복구 전환 메시지를 보내지 않음. 알림 전송 증적이 없는 Issue가 정상 전환을 맞으면 복구 Telegram을 보내지 않고 `알림 미전송` 증적을 남긴 뒤 종료함. 따라서 장애 알림이 수신됐는지와 이후 정상 점검이 모두 확인되어야 복구 알림이 발송됨.

### 감시 경로 실패 알림

공개 health 결과와 별도로, `Public Uptime Monitor Path Observer`가 완료된 공개 감시 실행을 읽어 감시 경로의 실패를 구분함. 이 관찰자는 원본 workflow의 고정된 job·Telegram step 결론만 조회하며, 원본 코드·artifact·실행 로그는 내려받거나 실행하지 않음.

| 구분 | Telegram 메시지 | GitHub Issue 처리 | 다음 정상 전환 |
|---|---|---|---|
| 감시 실행 실패 | `[감시 실행 실패]` | `[SRE] 공개 감시 경로 장애` Issue를 열거나 유지함 | 다음 성공적으로 끝난 점검에서 `[감시 경로 복구]`를 1회 전송하고 Issue를 닫음 |
| Telegram 전달 실패 | `[감시 알림 전송 실패]`를 전송할 수 있을 때만 보냄 | 전달에 성공하기 전까지 성공 marker 없이 Issue를 유지함 | 다음 성공적으로 끝난 점검에서 이전 전달 성공 기록이 있을 때만 복구를 알림 |
| 취소·건너뜀·대기시간 초과 | 알리지 않음 | Issue를 변경하지 않음 | 해당 없음 |

관찰 workflow 자체의 Telegram 전송이 실패하면 Telegram으로 즉시 알릴 수 없으므로 Issue 증적만 유지함. 다음 원본 공개 감시 실행에서 Telegram 전송을 다시 시도함. Telegram Bot token, Chat ID, API 응답 본문, 원본 실행 오류 원문은 Telegram·Issue·workflow 출력에 기록하지 않음.

GitHub Actions의 예약 실행 자체가 시작되지 않는 경우는 이 workflow로 확인할 실행 결과가 없으므로, 예약 실행 누락을 따로 추적하는 외부 제공자 없이 감지할 수 없음. 수동 확인이 필요하면 GitHub Actions 실행 이력과 열린 `[SRE] 공개 감시 경로 장애` Issue를 확인함.

### K3s 뉴스 수집 지연 알림

`NewsCollectionStale`는 뉴스 수집 성공 시각·시도 시각·연속 실패 수를 기준으로 Alertmanager가 감지함. 수집 지연만 전달할 때는 `[뉴스 수집 지연]`과 `다음 수집 상태를 확인 중입니다.`를 표시함. 조건 해제 시에는 `[뉴스 수집 경고 해제]`를 표시함. 뉴스 수집 경고는 K3s 안에서 관측한 수집 지표에 근거하며 공개 접속은 GitHub Actions가 별도로 확인함. 이 알림 경로는 crawler의 자동 재시작 또는 자동 복구를 수행하지 않음. 수신 시 Prometheus target과 crawler 로그·스케줄러 상태를 확인함.

### N100 직접 Tunnel 알림

N100 감시기는 `cloudflared-personal-server.service`의 상태와 Tunnel 프로세스를 주기적으로 확인함. Tunnel 장애가 2회 연속 확인되면 `[개인서버 장애]` 메시지를 1회 전송하고 로컬 복구를 시도함. 한 번의 실패 뒤 정상으로 돌아오면 메시지를 보내지 않음. 장애 메시지를 성공적으로 보낸 뒤 Tunnel 서비스와 프로세스가 정상으로 돌아오면 `[개인서버 복구]` 메시지를 1회 전송함.

Windows 예약 작업은 `PersonalServer-WSL-KeepAlive`와 Supervisor를 각각 `BootTrigger`와 `Password` LogonType으로 등록해 로그인 없이 부팅 시 실행함. `-InstallTask` 등록 때 Task Scheduler 암호는 운영자가 N100 콘솔에서 직접 입력하며, 암호는 Git·문서·로그·명령 출력·환경 변수에 평문으로 저장하거나 출력하지 않음. Supervisor는 Docker와 Caddy의 준비 상태를 확인해 스택을 기동한 뒤 3분 주기 Daemon을 자식으로 관리함. Docker와 Caddy 준비 상태는 각각 5초 간격으로 최대 120초 동안 확인함. Daemon이 비정상 종료되면 15초 뒤 재기동하고, Supervisor·Daemon 잠금으로 중복 실행을 막음. N100 Tunnel은 로컬 NodePort·서비스·프로세스·공개 health가 모두 정상일 때만 정상으로 판정하며, NodePort 장애는 Tunnel 알림·재기동 대상에서 제외함. 이 구조는 Tunnel 감시가 Daemon 종료나 active-but-disconnected 상태에서 멈추지 않게 하는 보완 경로이며, N100 전원·네트워크·WSL 또는 Windows 작업 스케줄러 자체가 동작하지 않는 경우는 복구·직접 알림 범위 밖임.

### 자동복구 실행 조건

Windows Daemon은 3분 점검 사이에 약 15초 간격으로 KeepAlive 작업 상태를 확인한다. 실행 중이던 작업이 연속 두 번 Ready이면 기존 잠금과 시도 한도 안에서 한 번 기동을 요청한다. 짧게 중단됐다가 스스로 복귀한 경우에도 최대 8회 준비 상태를 확인한다. NodePort와 로컬 Caddy HTTPS가 정상이고 터널 단위가 inactive이며 cloudflared 프로세스가 없을 때만 시작한다. 기동 직전에 다시 확인한다. 이 경로에서는 이미 동작하는 터널이나 전체 스택을 재시작하지 않는다. 15초보다 짧은 중단을 놓치면 기존 주기 점검이 담당한다.

호스트 지표 수집 실패와 MT4 감시 실패는 복구 주기를 막지 않는다. 적용 때는 기존 Supervisor가 관리하는 단일 Daemon만 교체한다. 재설치나 Supervisor 중복 기동을 피하고 복구 이벤트와 외부 응답을 함께 확인한다.

Portal과 터널은 연속 실패 임계치에 도달한 뒤 복구 시도를 차감하기 전에 재확인합니다. 같은 구성요소의 연속 복구 실패 상한은 3회입니다.

- Portal은 K3s API와 WSL이 응답하고 단일 복제본의 배포가 이미 끝났지만 가용 복제본이 없음을 다시 확인해야 재시작합니다. 계획 정지, 변경 반영 중, 삭제·일시정지, 이미 정상, 상태 조회 불가일 때는 조치를 보류합니다.
- 터널은 내부 NodePort 응답을 먼저 확인합니다. 내부가 실패하면 터널 재시작을 보류합니다. 로컬 서비스·프로세스와 공개 응답까지 정상으로 돌아오면 재시작하지 않습니다.
- [장애 이력](operations-reference.md#장애-이력과-재시도)은 내부 Alertmanager 경고 기준입니다. Windows 복구 시도 기록은 아래 자동복구 이력에서 따로 확인합니다.

### N100 전원 점검

2026-12-26 확인한 전원 연결 상태의 일반 절전과 최대 절전 대기 시간은 모두 0초(사용 안 함)입니다. 예약 이벤트 등으로 사용자 없이 절전에서 깨어난 뒤 적용되는 [무인 절전 타이머](https://learn.microsoft.com/en-us/windows-hardware/customize/power-settings/sleep-settings-sleep-unattended-idle-timeout)는 120초입니다. 기존 값은 유지했습니다.

2026-12-25 11:31 KST에 Windows 전원 끄기 요청이 기록됐으며 전원 전환 기록의 복귀 시각은 13:14입니다. Prometheus에 102분과 2분의 공백이 있었습니다. 이를 유휴 절전 타이머 때문으로 단정하거나 서비스 장애 104분으로 집계하지 않습니다.

```powershell
powercfg.exe /query SCHEME_CURRENT SUB_SLEEP STANDBYIDLE
powercfg.exe /query SCHEME_CURRENT SUB_SLEEP HIBERNATEIDLE
powercfg.exe /qh SCHEME_CURRENT SUB_SLEEP UNATTENDSLEEP
```

### 재시작 뒤 초기 점검

Supervisor가 잠금을 획득하고 시작되면 `supervisor_started` 이벤트를 기록함. `BootTrigger`에 의한 시작, 예약 작업 재시작, 수동 `-Supervisor` 실행은 모두 같은 이벤트를 기록하므로 Windows 부팅의 증명으로 사용하지 않음. WSL·K3s·Portal의 정상 여부는 별도 `post_boot_check` 결과로 확인함. Supervisor는 스택 준비를 확인하는 초기 대기 후 `post_boot_check`를 정확히 1회 수행함. 스택 기동이 실패한 경우에도 이 초기 점검을 수행함. 초기 점검은 WSL, K3s, Portal 상태를 확인하고, Tunnel이 정상인 경우 `https://len.pe.kr/health`를 10초 간격으로 3회 호출해 모두 HTTP 200인지 확인함. 시작·완료·실패 결과는 `recovery-events.jsonl`에 이벤트로만 기록하며, 초기 점검 자체에 대한 신규 Telegram 메시지는 발송하지 않음. Telegram은 기존 정책대로 Cloudflare Tunnel 장애·복구 전환에만 사용함.

`post_boot_check`와 종전 `boot_observed` 구현의 N100 적용과 검증을 완료함. 2026-09-18 15:49 재부팅 뒤 종전 `boot_observed` 이벤트와 외부 health 10초 간격 3회 HTTP 200을 확인했음. 2026-09-23 승인된 Windows 재부팅 뒤에는 두 BootTrigger 작업과 WSL이 `Running`으로 시작됐고, `supervisor_started` 뒤 `post_boot_check=passed`, Tunnel 정상, 외부 health는 10초 간격 3회 모두 HTTP 200으로 확인함. 초기 점검 결과는 `recovery-events.jsonl`의 `post_boot_check` 이벤트로 확인하며, 이후 자동복구 변경이 있을 때도 같은 기준으로 재검증함.

N100 알림 자격증명은 `window` 사용자 계정의 Windows Credential Manager에서 `personal-server-tunnel-telegram` 대상을 읽음. 일반 자격 증명의 사용자 이름에는 Telegram Chat ID를, 암호에는 Bot token을 입력함. 실제 값은 명령 출력·문서·로그에 표시하지 않음.

| 항목 | 기준 |
|---|---|
| 자격증명 저장소 | Windows Credential Manager |
| 대상명 | `personal-server-tunnel-telegram` |
| 값 형식 | 사용자 이름=Telegram Chat ID, 암호=Bot token |
| 금지 위치 | Git, 평문 설정 파일, 환경 변수, `recovery-state.json`, 로그 |
| 장애 알림 | Tunnel 장애 최초 감지 시 1회, 전송 실패 시 다음 점검에서 재시도 |
| 복구 알림 | 장애 알림 전송이 확정된 뒤 Tunnel 정상 전환 시 1회 |

장애 알림 전송 확정 여부만 상태 파일에 보관하며, 자격증명 원문·Telegram API 응답·메시지 식별자는 기록하지 않음. 정상 점검마다 알림을 반복하지 않으며, 감시기와 GitHub Actions는 서로 독립적으로 전환을 판단하므로 동일 장애에 두 경로의 메시지가 수신될 수 있음.

### N100 자동복구 이력 확인

감시기는 장애 감지·복구 요청·조치 실행 결과·Tunnel 알림 전환과 `supervisor_started`·`post_boot_check`를 `C:\personal-server\data\recovery-events.jsonl`에 기록함. 예전 이력에서는 Supervisor 시작 항목이 `boot_observed`로 남아 있을 수 있음. 정상 주기 점검은 기록하지 않으며 최근 200건만 유지함. 두 이벤트 모두 기존 UTC `timestamp`를 사용하며, 이벤트 기록은 Telegram 알림을 발생시키지 않음. 조치 실행 결과가 `accepted`여도 실제 정상 복구는 다음 점검의 `health_restored` 이벤트로만 확인함. 각 행에는 UTC 저장 시각, 구성요소, 이벤트, 결과, 수행 동작만 포함하고 자격증명·명령 인수·Telegram 응답은 기록하지 않음.

Windows PowerShell에서 최근 이력을 화면 확인용 시각으로 보려면 다음 읽기 전용 명령을 사용함.

```powershell
Get-Content C:\personal-server\data\recovery-events.jsonl |
  ForEach-Object {
    $event = $_ | ConvertFrom-Json
    [pscustomobject]@{
      시각 = ([DateTimeOffset]::Parse($event.timestamp)).ToOffset([TimeSpan]::FromHours(9)).ToString('yyyy-MM-dd HH:mm')
      구성요소 = $event.component
      이벤트 = $event.event
      결과 = $event.status
      동작 = $event.action
    }
  } | Format-Table -AutoSize
```

## 최초 설정

GitHub 저장소의 `Settings` → `Secrets and variables` → `Actions`에서 아래 Repository secret 두 개를 추가함.

| Secret 이름 | 값 | 비고 |
|---|---|---|
| `UPTIME_TELEGRAM_BOT_TOKEN` | Telegram Bot token | 기존 SRE 알림 Bot을 사용 가능함 |
| `UPTIME_TELEGRAM_CHAT_ID` | 수신할 개인 또는 그룹 chat ID | 기존 SRE 수신처를 사용 가능함 |

Secret 값은 Git, workflow 출력, GitHub 이슈에 기록하지 않음.

N100 직접 알림 자격 증명은 **일반 자격 증명**으로 등록함. 대상명은 정확히 `personal-server-tunnel-telegram`으로 입력하고, 사용자 이름에는 Telegram Chat ID, 암호에는 Bot token을 입력함. Windows 자격 증명이나 도메인 자격 증명이 아닌 일반 자격 증명을 사용해야 함. 등록·확인 과정에서 Bot token과 Chat ID를 명령 출력, 문서, 로그 또는 채팅에 노출하지 않음.

## 외부 헬스 체크

N100에 접속하지 않고 노트북에서 공개 주소를 확인할 수 있습니다. 집 밖에서의 접속을 재현하려면 휴대전화의 모바일 데이터 핫스팟에 노트북을 연결하고 Windows PowerShell에서 아래 명령을 실행합니다. SSH와 관리자 권한은 필요 없습니다.

```powershell
$hostsToCheck = 'len.pe.kr', 'news.len.pe.kr', 'memo.len.pe.kr', 'books.len.pe.kr', 'trades.len.pe.kr'
foreach ($site in $hostsToCheck) {
    $url = "https://$site/health"
    $code = curl.exe --disable --silent --show-error --max-time 20 --output NUL --write-out '%{http_code}' $url
    if ($LASTEXITCODE -eq 0 -and $code -eq '200') {
        "정상 $url HTTP 200"
    } else {
        "확인 필요 $url (curl 종료 코드 $LASTEXITCODE, 응답 코드 $code)"
    }
}
```

- **판정** — 각 요청이 20초 안에 오류 없이 HTTP 200을 반환해야 합니다. 리디렉션은 따라가지 않습니다. `000`은 HTTP 응답 코드를 받지 못했다는 뜻입니다. 재구축 후에는 각 주소를 10초 간격으로 3회 확인합니다.
- **교차 확인** — [GitHub Actions 실행 기록](https://github.com/Len-Yoon/personal-server/actions/workflows/public-uptime-monitor.yml)에서 최근 실행 시각과 `Check public service health` 단계의 실패 대상을 확인합니다. 예약은 5분 간격이지만 실행이 지연될 수 있습니다. 기록이 오래됐다면 아래 수동 점검을 이용합니다.
- **결과 해석** — 노트북에서만 실패하면 다른 네트워크에서 다시 확인합니다. 두 경로에서 모두 실패하면 해당 서비스와 공통 경로인 Cloudflare Tunnel·Caddy를 확인합니다. 다섯 곳이 모두 실패해도 N100 전원 장애로 단정할 수 없습니다.

PowerShell 명령은 공개 응답만 조회합니다. GitHub Actions를 직접 실행하면 위 알림 기준에 따라 장애 이슈와 Telegram 알림이 갱신될 수 있습니다.

## 수동 점검

GitHub 저장소의 `Actions` → `Public Portal Uptime Monitor` → `Run workflow`를 선택해 즉시 실행 가능함. 공개 health와 기능 점검이 모두 정상이고 열린 장애 이슈가 없으면 Telegram 메시지를 보내지 않음.

`Public Service Functional Probe`는 별도 수동 점검임. Portal·뉴스·유튜브·책·거래의 공개 `/health` 응답에서 서비스 이름과 상태를 검사함. 뉴스·유튜브·책은 공개 `/ready`도 검사함. Portal은 관리자 로그인 양식, 거래는 로그인 이동과 비밀번호 양식을 비인증 상태에서 확인함. Portal과 거래 결과지의 `/ready`는 K3s 내부에서 확인하며 공개 점검에는 포함하지 않음. 기능 점검은 실제 로그인이나 쓰기, Telegram 발송을 수행하지 않음.

2026-12-04 13:41 KST, PR #722 병합 후 수동으로 실행한 첫 점검을 확인함. 공개 health 5곳이 모두 HTTP 200이어서 장애 전환 및 Telegram 전송 단계는 건너뜀. N100에서는 배포된 relay의 상태 검사와 뉴스 수집 지연·경고 해제 메시지 형식을 발송 없이 검증함. [첫 공개 점검](https://github.com/Len-Yoon/personal-server/actions/runs/47268386127)

2026-12-05 21:57 KST 예약 실행에서 공개 health 5곳이 모두 HTTP 200으로 성공함. 장애 전환이 없어 Telegram 전송 단계는 건너뜀. [예약 점검 결과](https://github.com/Len-Yoon/personal-server/actions/runs/47522341837)

N100 직접 알림은 다음 순서로 수동 검증함.

1. 외부 health가 정상인지 먼저 확인함.
2. `window` 사용자로 `cloudflared-personal-server.service`만 중지함.
3. 즉시 서비스가 `inactive`이고 외부 health가 실패하는지 확인함.
4. 감시 주기와 장애 임계치가 경과할 때까지 수동 재시작하지 않음.
5. Tunnel 서비스가 자동으로 다시 `active`가 되고 외부 health가 HTTP 200으로 복구되는지 확인함.
6. Telegram에서 장애 1회와 복구 1회가 수신되는지 확인함.
7. 상태 파일에 자격증명 원문이 없고, 검증 종료 후 외부 health가 정상인지 확인함.

Credential Manager 등록 여부는 자격증명 원문을 출력하지 않고 대상의 존재 여부, 감시기의 설정 상태와 실제 전송 결과로만 확인함. 검증 실패 시 서비스는 수동으로 복구하되, Bot token이나 Chat ID를 채팅·로그·이슈에 붙여 넣지 않음.

## 동작 범위와 한계

- GitHub Actions는 5분 간격으로 실행하도록 예약함. 2026-12-05에는 12:53 KST와 21:57 KST 사이에 약 9시간의 실행 공백이 관측됐음. 실행 공백의 원인은 확인 필요하며, 장애 판정이나 복구 시간 측정에서 실제 점검 간격을 확인해야 함. 즉시 확인이 필요하면 수동 점검을 실행함. [12:53 예약 실행](https://github.com/Len-Yoon/personal-server/actions/runs/47475725589) · [21:57 예약 실행](https://github.com/Len-Yoon/personal-server/actions/runs/47522341837)
- 재부팅이 점검 사이에 끝나면 장애 전환이 확인되지 않으므로 알림을 보내지 않음.
- 이는 재부팅 알림 기능이 아니라, 외부에서 실제 접속 실패를 확인했을 때만 알리는 기능임.
- 완료된 GitHub Actions 실행의 실패와 Telegram 전달 실패는 감시 경로 Issue·Telegram 전환으로 구분함. 다만 GitHub Actions 예약 실행 자체가 시작되지 않는 경우는 외부 제공자 없이 감지하지 못함.
- N100 직접 알림은 N100 전원·WSL·네트워크 또는 Credential Manager 접근이 불가능한 경우 전송되지 않음. 이 경우 HetrixTools가 Portal을, GitHub Actions가 공개 주소 5곳을 계속 점검함.
- HetrixTools, GitHub Actions, N100은 각각 독립적으로 점검하므로 장애·복구 메시지가 중복 수신될 수 있음. 각 경로는 자체 상태 전환 기준으로 중복을 억제함.
