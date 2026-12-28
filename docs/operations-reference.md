# 운영 참조

## 주간 운영 보고

**2026-12-28 확인** · N100 릴레이의 `week_sent`에 12월 28일이 기록됐습니다. 전송 성공 기록이며 단말 수신 여부는 별도입니다. 첫 보고는 집계를 시작한 12월 26일 이전 백업을 소급하지 않습니다.

기존 Telegram SRE 릴레이가 월요일 09:10 KST 이후 약 5분 간격으로 전송 여부를 확인합니다. 별도 예약 작업은 만들지 않습니다. 월요일 안에 다시 시작하면 재시도하고 화요일부터는 지난 주 보고서를 소급 발송하지 않습니다. 시각은 UTC로 저장하고 화면에 한국 시간으로 표시합니다.

| 항목 | 읽는 방법 |
|---|---|
| Portal 복제본 | 월요일 09:10 기준 직전 7일의 1분 단위 관측 중 가용 복제본이 1개 이상인 비율입니다. 외부 접속률은 HetrixTools에서 별도 확인합니다. 10,080분 중 누락이 있으면 목표 판정을 보류합니다. |
| 백업 | 직전 화요일부터 보고일 월요일까지 7종씩 49건입니다. 매일 09시 이후 기존 점검의 최신 결과를 요일별로 기록합니다. 보고 당일은 발송 시점 기준입니다. 관측하지 못한 날은 확인 불가로 셉니다. |
| 장애 | 릴레이에 저장된 Alertmanager 발생·복구를 각각 집계합니다. 외부 감시·터널과 알림 시험은 제외합니다. 정확한 두 시각을 확인한 복구만 평균에 포함합니다. 처음 시작한 주와 기록 한도에 걸린 구간은 부분 집계입니다. |
| 자원 | 7일 동안 15분 간격으로 관측한 노드 CPU·메모리, Windows C: 디스크 사용률의 표본 평균입니다. 조회 실패는 확인 필요로 표시합니다. |

### 장애 이력과 재시도

기존 상태 ConfigMap에 해시한 식별자, 시각, 사전에 정한 원인 코드와 시각 추정 여부만 기록합니다. 원본 경고 본문과 사용자 입력은 기록하지 않습니다. 이력은 최대 256건·96KiB이며 경고 처리 또는 주간 정리 때 14일이 지난 기록을 정리합니다. 원인 표시는 발생 당시 지표에 근거한 추정입니다. 원본 시각이 없으면 수신 기준임을 표시합니다.

전송 거부 시 다음 확인 때 재시도합니다. 전송 성공 후 기록만 실패하면 같은 프로세스에서는 기록을 재시도합니다. 그 사이 재시작하면 중복 전송될 수 있습니다. 이력 저장에 실패하면 기존 알림 전달을 우선하므로 집계에서 빠질 수 있습니다. 확인할 때는 릴레이 로그의 오류 종류와 최근 발송 날짜만 확인하고 ConfigMap 전체나 Telegram 자격 증명을 출력하지 않습니다.

## 2026-12-03 운영 기준

N100 Windows에서 WSL 기반 K3s와 Docker Compose를 운영함. 현재 배치와 새 호스트 재구축 순서는 [프로젝트 README](../README.md)와 [N100 재구축 런북](20261203_N100_재구축_런북.md)을 따름. 이전 Hyper-V VM A/B 및 PostgreSQL 동기 복제 검증은 [N100 VM 운영 기록](n100-vm-operations.md)에 보관함.

현재 N100 개인 서버의 서비스 구조와 일상 점검 기준 문서임. 이 서버는 서비스 실행뿐 아니라 관측성, 장애 감지, 복구, 백업·복원 검증, 알림을 연결한 SRE 운영 체계로 관리함. 비밀값은 `.env`, Kubernetes Secret, GitHub Secret에만 보관하며 이 문서·명령 출력에 기록하지 않음.

## 현재 런타임

**Cloudflare Tunnel → Caddy → K3s Portal·Crawler Worker·Book Memo·YouTube Memo** 경로로 공개 서비스를 제공함. 거래 결과지도 공용 Caddy에서 K3s Service로 전달함. 차량 OAuth callback은 별도 비공개 upstream을 사용함.

| 구성 | 실행 위치 | 상태 데이터 |
|---|---|---|
| `portal-web` | K3s `personal-server` namespace | `portal-web-files-dynamic`, `portal-web-state-dynamic` PVC |
| `crawler-worker` | K3s `personal-server` namespace | `crawler-worker-data` PVC |
| `youtube-memo` | K3s `personal-server` namespace | `youtube-memo-data` PVC |
| `book-memo` | K3s `personal-server` namespace | `book-memo-data` PVC |
| `trade-results`, `trade-results-collection-monitor` | K3s `personal-server` namespace | 거래 결과지 전용 PVC. 수집기는 Windows MT4 원본 갱신과 서버 반영 지연을 따로 점검 |
| `system-agent`, `homeops-executor` | Docker Compose 내부 경계 | 호스트 상태·제한형 운영 작업 |
| `car-care-worker` | Docker Compose | 차량관리 데이터·Telegram |
| Prometheus·Grafana·Alertmanager relay | K3s `monitoring` namespace | monitoring PVC와 Kubernetes Secret |

## 컨테이너 실행 권한

저장소의 앱·운영 도구 Dockerfile 12개는 모두 `USER 10001:10001`을 지정함. 실제 실행 이미지와 데이터 접근 권한은 서비스별 배포 증적으로 확인함. Caddy는 내부 80·443 포트 binding에 필요한 `NET_BIND_SERVICE` capability만 사용함.

Portal PVC는 `portal-web-files-dynamic`, `portal-web-state-dynamic` 두 개임. Portal은 평상시 K3s 1개로 실행하며, 공유 세션·파일 쓰기 조정·온라인 snapshot을 검증한 승인 범위의 롤링 교체 중 최대 2개를 허용함. Book·YouTube·Crawler의 K3s 단일 writer 기준과 구분하며 Compose Portal을 동시에 실행하지 않음. Portal non-root 이미지 교체 전에는 두 PVC의 UID/GID `10001:10001` 읽기·쓰기·디렉터리 접근 권한을 확인함. 권한 불충족 시 Deployment를 변경하지 않으며, PVC 권한 정렬은 자동화하지 않고 별도 운영 승인 아래 최소 범위로 수행함.

## 공개 도메인

| 도메인 | 현재 대상 |
|---|---|
| `len.pe.kr`, `portal.len.pe.kr`, `file.len.pe.kr`, `admin.len.pe.kr`, `portfolio.len.pe.kr` | K3s `portal-web` |
| `news.len.pe.kr` | Cloudflare Tunnel → Caddy → K3s `crawler-worker` Service |
| `memo.len.pe.kr` | Cloudflare Tunnel → Caddy → K3s `youtube-memo` Service |
| `books.len.pe.kr` | Cloudflare Tunnel → Caddy → K3s `book-memo` Service |
| `trades.len.pe.kr` | Cloudflare Tunnel → Caddy의 전용 루프백 리스너 → K3s `trade-results` Service |
| `car.len.pe.kr` | `car-care-worker` OAuth callback. Caddy가 아닌 별도 Cloudflare Tunnel ingress의 비공개 callback upstream |

## 운영 상태 확인 기록

### 2026-12-27 N100 대조

| 구분 | 확인 결과 |
|---|---|
| 웹·수집 | 공개 5곳의 상태 응답은 HTTP 200이었습니다. MT4 업로더는 2분 주기로 활성화됐고 후속 예약 실행에 성공했습니다. |
| 일일 백업 | 02:30에 시작하는 순차 작업과 거래 원장·HomeOps 후속 작업이 성공했습니다. 7종 모두 검증으로 기록됐습니다. 같은 날 새벽 백업 이후 반영한 새 이미지의 정기 백업은 다음 실행 기록으로 판정합니다. |
| 가용성 | 12월 25일과 26일(UTC)에는 각각 425개, 33개의 15초 표본을 판정할 수 없었습니다. 관측 자료 검증은 성공했지만 해당 일자의 기록은 부분 수집입니다. [SLO 집계 기준](slo-baseline.md) |
| 운영과 실습 | 운영 배포와 별개인 롤백 실습 1개와 Loki 실습 3개는 복제본 0으로 중지했습니다. 실습 볼륨은 유지했습니다. |
| 보안 | [이미지 교체와 검사 범위](security-hardening.md) 및 [사용자 타이머별 활성 상태](ops-housekeeping.md)를 구분합니다. |

운영 판정은 현재 Job·원본 백업/복원 증적·만료·공유잠금·앱별 writer 경계·Ready와 외부 health를 함께 대조함. 코드 병합·Job 종료·업로드 성공만으로 복원 가능성과 알림 수신을 확정하지 않음. 백업 생성 시각과 상태 조회 시각을 구분하며 다음 정기 실행까지 유효하지 않은 이전 증거는 재사용하지 않음.

[백업 운영 기준](#차량-db-백업과-자동-보관)과 [현재 확인 필요 사항](20260921_프로젝트보완_개발계획.md#확인-필요-사항)을 기준으로 점검함.

## 일상 상태 확인

N100 WSL에서 실행함.

```bash
cd /mnt/c/personal-server
curl --fail --silent --show-error https://len.pe.kr/health
sudo k3s kubectl -n personal-server get deploy,pod,pvc
bash infra/k8s/tools/sre-health-audit.sh
```

Grafana, Prometheus, Telegram relay, Portal PVC 백업은 [K3s 운영 문서](../infra/k8s/README.md)를 따름.

2026-12-08 당시 모니터링은 Helm 리비전 11(`kube-prometheus-stack 94.5.0`)이며 복귀용 리비전 9·10을 보존함. 리비전 11에서 Grafana 대시보드·데이터소스 사이드카의 이미지 참조 두 곳을 교체함. 전후 수집 대상 18개, 전체 규칙 224개, Alertmanager 설정 일치를 확인함. 시험 규칙의 발화·해제에 대한 Telegram API 수락은 리비전 10 적용 때 검증함. [모니터링 배포·복귀 절차](../infra/k8s/README.md#대시보드를-보존하는-helm-렌더업그레이드) · [리비전 11 검증 기록](https://github.com/Len-Yoon/personal-server/pull/748)

이후 2026-12-10에는 같은 차트에서 Grafana 사이드카 보안 업데이트를 리비전 13으로 적용함. [운영 적용 기록](../infra/k8s/monitoring/security-candidates/README.md)

`kubectl top`용 metrics-server는 K3s 기본 AddOn에서 관리함. HTTP/2 수정 이미지를 적용했고 `.skip`으로 기본 Deployment·ServiceAccount 매니페스트의 재적용을 건너뛰도록 설정함. 운영 적용 후 메트릭 갱신을 확인했으며 재기동 후 유지 검증은 맥 격리 환경 기준임. [metrics-server 운영·복구 기준](../infra/k8s/README.md#metrics-server-이미지-유지와-복구)

Loki 로그 관측 실습은 `observability-lab` namespace의 전용 자원과 `monitoring`의 전용 Grafana ConfigMap 2개만 대상으로 함. 적용·검증·명시적 롤백 명령 및 PVC 보존 기준은 [K3s 운영 문서의 Loki 실습 절](../infra/k8s/README.md#loki-로그-관측-실습)을 따름. [운영 검증 결과](reviews/20261004_Loki_Ansible_실습_N100운영검증결과.md)에 최초 조회 실패와 미검증 항목을 분리 기록함.

## 차량 DB 백업과 자동 보관

현재 적용된 백업·보관·감시 기준임. [현재 검증 상태](20260921_프로젝트보완_개발계획.md)와 [차량 자동화 상세 안내](../car-care-worker/tools/automation/README.md)를 참조함.

전체 백업은 매일 02:30 KST에 시작함. 아래 기존 5개 서비스 백업이 성공한 뒤 거래 원장, HomeOps 실행기 원장 순서로 진행함. 2026-12-03 기준 개별 실백업 격리 복원 결과와 첫 전체 정기 실행 확인 범위는 [N100 재구축 런북](20261203_N100_재구축_런북.md)에 기록함.

| 항목 | 현재 적용 기준 | 비고 |
|---|---|---|
| 일정 | 매일02:30 KST Portal→Book→YouTube→Crawler→차량 DB | 별도05:30 차량 timer는disabled/inactive. 기존 네 단계 모두 성공한 뒤 차량 호출 |
| 대상 | 차량관리 SQLite DB만 기존 전용 원격 폴더에 암호화 보관 | OAuth·자격 증명 데이터는 백업 대상 제외 |
| 변경 없음 | 논리 내용이 같으면 업로드·원격 정리 생략 | 일요일에는 실제 업로드·재다운로드·격리 복원 검증 |
| 원격 보관 | 일간7·주간4·월간3 구간별 최신본과 전체 최신7개 안전 하한 | 같은 초 동률 보존. 새 백업·복원 성공 뒤 정확 계획/현재 inventory/암호문 digest/최신 실복원 검증 후 삭제 |
| 차량 자체 감시기 | 30일 지난 성공 Pod·완료journal 쌍만 검사당 최대1개 정리 | 최신·실패·불확실 기록, 백업/보관 증적·삭제 기록 보존 |
| [별도 보존 타이머](ops-housekeeping.md) | `ps-retention`이 14일 지난 차량 백업 성공 Pod만 하루 최대 5개 정리 | 완료 저널과 Drive 백업 파일은 대상에서 제외 |
| 누락 감지 | 서버user timer5분,09:00 이후 당일 미완료 통보 | 백업 재실행 없음. 최초02:30 이후 활성화한 날은 다음날부터 판정 |
| 상태 표시 | 인증 관리자 화면에서 차량 DB 원본 증적·최근 실행·정리 결과 표시 | 복원 증거는원본시각+8일. 관측·변경 없음 시각으로 유효 기간 연장하지 않음 |
| 잠금 | 기존 공유잠금 사용, 생산 중 모니터 게시·알림·정리 유예 | 잠금이 비정상적으로 계속 점유되면 누락 알림도 지연될 수 있음 |
| 실제 확인 | 원격 암호문 digest·최신본 복원·인증 화면/API 정상·비인증 상세 숨김 | Portal 외부·Relay 내부 health각10초 간격3회 정상 |
| 정기 실행 확인 | 2026-10-19 02:30~02:40 다섯 단계 자동 실행·당일 백업/격리 복원 성공 | 차량 신규 업로드·복원 성공이며 무변경 skip 아님. 잠금 해제·단일 writer·네 앱 외부 health/readiness 3회 정상 |
| 확인 필요 | 차량 원격 보관 실제 삭제·30일 성공 기록 정리·Telegram 단말 수신 | 차량 이번 정리는 no_op·삭제 0·보존 7. 네 앱 원격 사본은 각 1개 자동 삭제 확인 |

## 12월 8일 예약 이미지 보안 교체 기준

SLO 일별 증적과 SRE 감사는 각 저장소 명세의 고정 이미지로 교체합니다. 기존 일정, 활성 상태, PVC, 서비스 계정은 보존하고 실행 중인 Job이 끝난 뒤 템플릿의 이미지만 갱신합니다.

| 대상 | 검증할 교체 이미지 | 적용 범위 |
|---|---|---|
| SLO 원본 보존 | `docker.io/library/personal-server-slo-observation-archive@sha256:ec86187693e878aff1b9cc62d60e15fe048a46876e1efd0f77f8130029895eba` | 원본 보존 CronJob. 신규 설치 명세는 정지 상태의 안전 기본값을 유지합니다. |
| 차량 DB 백업 | `docker.io/library/personal-server-portal-pvc-backup@sha256:1762028ba49cdc4ffcb22f1ebf8ce2f7ac29aed9d103e78dce3895d933195543` | 차량 백업 실행 서비스의 이미지와 실제 amd64 이미지 ID를 대조합니다. 순차 실행·시간·백업 저장소는 보존합니다. |

운영 반영과 다음 정기 Job에서 실행된 이미지 ID는 별도 운영 증거로 확인합니다.

## 저장소 개선의 적용·검증 기준

다음 기능은 운영 이미지·소스·설정에 반영됨. [개발·운영 현재 상태](20260921_프로젝트보완_개발계획.md#추가-개선의-저장소운영-경계)의 검증 경계를 따르며, 신규 백업 이미지 적용 후 첫 정기 실행은 2026-10-19 당일 백업·복원 증적으로 확인했으며 실제 알림 수신은 별도 확인 대상임.

### 포트폴리오 동시 편집

편집 화면의 원본 내용 버전을 저장 요청에 포함하고 프로세스 간 잠금 안에서 현재 버전과 비교함. 오래된 요청은 409로 거절하고 작성 내용·서버 최신 내용을 비교할 수 있게 유지함. 최신 버전으로 전환하려면 사용자가 비교 버튼을 명시적으로 선택해야 하며 자동 덮어쓰기는 하지 않음. 로그인·초안 복구에도 원래 버전을 보존하고 구형 초안의 버전을 임의로 최신 값에 연결하지 않음. HTML 폼 줄바꿈은 LF로 정규화함. 같은 내용의 응답 유실 재전송은 재쓰기 없이 성공으로 처리함. 2026-10-18 사용자 승인으로 기존 Portal runtime Secret에 전용 `PORTFOLIO_ADMIN_PASSWORD`를 설정하고 외부 HTTPS 로그인·실제 저장·동일 요청 무재쓰기·과거 revision 409·시험 데이터 정리를 검증함. 전용 비밀번호는 Mac 로그인 키체인의 전용 항목에 보관하며 일반 파일·명령 인자·로그에 복제하지 않음. 공백 시험은 공개 안내를 유지했으며 일반 Markdown 제목·한글 문단의 실제 공개 표시도 별도로 확인함. 시험 생성 파일과 빈 폴더를 제거해 원래 부재 상태·기본 안내 화면으로 복원함.

### 준비 상태와 보관 용량

Book·YouTube 신규 기본 manifest와 생성 검증은 readiness `/ready`, liveness `/health`를 사용함. 이미 존재하는 비활성 원복 자산의 readiness `/health`는 호환 검사에서 허용하며 자동 변경하지 않음.

Prometheus의 실제 로드된 보관 설정은 `1w or 3GiB`이며 7일과 `retentionSize: 3GB` 중 먼저 도달하는 기준으로 보관함. 요청 용량 5Gi의 일부를 WAL·head·compaction에 남기지만 local-path PVC 요청 값은 호스트 디스크 강제 할당량이 아니며 정확히 7일 보존을 보장하지 않음. Loki 실습의 24시간 retention도 즉시 삭제·디스크 사용량 상한을 뜻하지 않음.

`NodeDiskPressure`는 DiskPressure 5분 지속, `PVCSpaceLow`는 사용 가능 공간 15% 미만 10분 지속 시 기존 `sre_telegram=true` 경로로 전달하도록 정의함. 규칙 정의와 실제 알림 수신은 별개임. `python3 infra/k8s/tools/monitoring-disk-audit.py`는 읽기 전용으로 Windows C:와 Bound PVC/노드 지표·전용 target·실제 로드된 규칙/식/기간/라벨을 대조함. 미제공은 GAP(exit 1), 읽기·증거 오류는 FAIL(exit 2)로 반환함. 현재 Windows C:·노드·PVC coverage는 PASS임. WSL root 전체의 실제 디스크·mount를 식별하는 직접 용량 감시는 이번 범위가 아니며 기존 노드/PVC 신호와 구분함. 읽기 전용 audit 자체는 알림을 보내지 않아 notification_delivery=NOT_TESTED를 유지하며, 아래 별도 시험의 실제 전송 증적 및 사용자 단말 수신과 구분함. 부분 지표나 수동 실측을 전체 호스트 coverage로 확대하지 않음.

### Windows 호스트 디스크 경보 운영

2026-10-19 읽기 전용 실측에서 Windows C: 공간은 정상이나 Prometheus 수집·경보 연결이 없는 공백을 확인함. WSL ext4의 노드/PVC 지표로 Windows C: 상태를 대신 판정하지 않음. 기존 Windows collector→host-metrics.json→system-agent 경로에 출처·고정 볼륨·총량/가용 bytes를 추가하고 기존 private bridge를 EndpointSlice ServiceMonitor로 수집함. 무효·누락·미래·노후 자료는 collection_ok=0으로 표시하고 원본 수집시각을 scrape 시각으로 덮어쓰지 않음.

전용 `HostDiskSpaceLow`는 fresh 원본의 C: 가용 15% 미만 10분, `HostDiskMetricsStale`은 자료 미제공/무효/35분 초과 노후가 5분 지속되면 기존 SRE 경로로 전달함. 원본 수집만 멈추는 경우 탐지까지 최대 약 40분과 평가·전송 지연이 걸리며, C: 이외 볼륨과 WSL root 전체의 직접 용량 감시는 이번 범위가 아님. 기존 노드/PVC 경보는 유지함. 전용 `HostDiskNotificationTest` 생성 도구는 실행 시점 기준 최대 5분 내 만료하는 시험 조건만 준비하며 Kubernetes·Telegram을 호출하지 않음. 실제 시험은 운영 승인 후 바로 생성·적용하고 발화·복구·정확한 시험 자원 제거를 확인함. 시험 메시지는 운영 장애가 아님을 고정 문구로 표시함. Telegram API 수락과 사용자 단말 실제 수신은 구분함.

2026-10-19 사용자 승인 후 검증된 소스·이미지, Windows child 수집기, 전용 ServiceMonitor·Rule을 운영 반영함. 정확한 한 target UP·fresh C: 지표와 호스트/노드/PVC 규칙 audit PASS를 확인함. 자동 만료 시험에서 발생·종료 Telegram API 수락과 Relay 원장 기록을 각각 확인한 뒤 정확한 UID/resourceVersion 조건으로 시험 Rule을 제거함. 발생·종료 메시지 모두 사용자 단말에서 실제 수신했음을 사용자 응답으로 확인함. [개발 계획의 승인 범위와 성공 기준](20260921_프로젝트보완_개발계획.md#호스트-디스크-감시경보-전달-보완)을 따름. 기존 supervisor·예약 작업·백업 일정·자격 증명 Secret·PVC·Caddy를 보존함. 새 수집 설정에 따른 기존 Prometheus 소유 생성 설정 Secret만 Operator가 자동 갱신했으며 소유 CR·UID/type·생성 설정 키를 확인함.

### 백업 보관 정리 결과

Portal 전용 폴더 전환 코드의 기본 목적지는 공용 원격 루트 아래 `portal`임. 다른 서비스의 전용 폴더와 동일한 구조를 사용하며, Portal 암호문 이름과 일간 7·주간 4·월간 3·최신 7개 하한 정책은 유지함. 독립 복원은 전용 폴더를 우선 조회하고 대상이 없을 때 공용 루트의 기존 Portal 사본을 조회함. 증거의 암호문 및 원본 해시 검사를 모두 통과해야 함. 운영 전환 시 전용 폴더의 접근과 복원 확인기의 호환을 먼저 검증하고, 승인된 기존 사본만 동일한 파일 ID로 이동한 뒤 생산자와 보관 정리 대상을 전환함.


Portal·Book·YouTube·Crawler·차량 DB의 관리자 표시는 백업·복원 원본 시각과 별도로 정리 시각·보존 수·확정 삭제 수·확정 회수 bytes·정리 사유를 표시함. 삭제 API 응답만으로 회수량을 확정하지 않으며 원격 목록에서 대상이 사라진 사실까지 확인한 항목만 집계함. 일부 삭제 후 실패하면 확인된 삭제량을 유지하고 보존 수는 확인 필요로 표시함. 구형 증적의 미제공 값은 0으로 바꾸지 않음.

사유는 증거 만료·불일치, 목록 변경·조회 실패, 삭제 실패·확인 불가 등 고정 코드로만 전달하며 경로·객체 ID·자격 증명·예외 원문을 API에 포함하지 않음. 정리 상태 조회가 복원 검증 시각이나 유효 기간을 연장하지 않음. 새 소비자인 Relay·Portal을 먼저 적용하고 기존 증적 호환을 확인한 뒤 생산자·monitor를 적용함. 네 CronJob의 이미지와 순차 실행기의 고정값은 일치하며 일정·suspend는 유지함. 차량은 기존 백업 실행 이미지·unit을 유지하고 검증된 host 소스만 사용함. 2026-10-19 정기 실행에서 네 앱의 당일 백업·복원과 정리 summary success·각 원격 사본 1개 삭제를 확인함. Portal 보존 12·회수 67,047,592byte, Book 보존 8·737,656byte, YouTube 보존 8·420,136byte, Crawler 보존 8·14,851,816byte임. 차량은 당일 신규 백업·복원 성공이며 보관 정리는 no_op(삭제 0·보존 7·회수 0byte)임. 차량의 기간 경과 실제 삭제·30일 성공 기록 정리까지 완료했다고 확대하지 않으며 수동 백업·삭제는 실행하지 않음.

### 백업 7종 완료 점검과 Telegram 알림

**운영 상태** · N100은 2026-12-25부터 이 기능을 활성화했습니다. 12월 27일에는 릴레이의 시작일과 후속 작업 관측 기록을 확인했습니다. 정상일에 메시지가 없어도 서비스별 완료 기록을 확인합니다.

**기본값은 비활성**입니다. 기존 02:30 순차 백업이나 개별 실패 알림을 바꾸지 않습니다. 활성화하면 SRE Telegram 릴레이가 한국 시간 매일 09:00부터 자정 전까지 약 5분마다 당일 기록을 확인합니다. 정상인 날은 메시지를 보내지 않습니다.

| 대상 | 읽는 근거 | 완료 기준 |
|---|---|---|
| Portal·책·유튜브·뉴스 | `personal-server/pvc-backup-sequence-state` | 당일 서비스별 `passed` 또는 복원 검증 후 정리만 실패한 `retention_failed` |
| 차량 DB | `personal-server/car-care-backup-state` | 10분 이내 관측된 당일 완료와 유효한 복원 증명. 변경 없음도 유효한 증명이 있으면 인정 |
| 거래·HomeOps | N100 사용자 서비스의 당일 성공 기록 | 거래 인계 완료 및 HomeOps 업로드 또는 기존 사본 재검증 성공을 각각 판정. 관측 시각이 15분보다 오래되면 확인 불가 |

- **완료 기록 없음**은 기한까지 성공을 확인하지 못한 경우입니다. 진행 중이거나 실패·건너뜀인 대상도 포함합니다. **확인 불가**는 조회 오류, 잘못된 형식, 관측 중단 등으로 판단할 근거가 부족한 경우입니다. Drive 원본을 삭제하거나 다시 백업하지 않습니다.
- 상태가 달라지면 영향받은 대상과 새로 완료한 대상을 한 메시지로 보냅니다. 모두 완료하면 정상 확인을 보냅니다. 전날 문제가 이어지면 다음 날 현재 회차를 다시 평가합니다. 이전 회차의 사본 복구를 의미하지 않습니다.
- 같은 날 같은 상태는 Telegram 전송 성공 후 `backup_daily_sent`에 저장해 중복을 억제합니다. 전송 거절은 다음 검사에서 재평가합니다. 전송 직후 저장만 실패하면 같은 프로세스에서는 저장만 재시도합니다. 이때 릴레이가 재시작되면 중복될 수 있습니다. 기존 개별 경고와 종합 점검은 독립적입니다.
- N100·K3s·릴레이 자체가 중단되면 이 경로도 멈춥니다. 점검은 기존 완료 기록을 읽으며 Drive 객체의 현재 존재나 오늘의 실제 복호화를 별도로 보증하지 않습니다.

#### 운영 적용과 원복

1. 운영 승인 후 검증한 커밋으로 N100을 동기화합니다. 기존 백업 완료 뒤 N100 WSL의 백업 실행 사용자로 `python3 -IB infra/k8s/tools/backup-tail-observer.py --check`를 실행합니다. 당일 거래와 HomeOps가 모두 `verified`인지 확인합니다. 로그가 부족하거나 단위 이름이 다르면 활성화를 보류합니다.
2. [릴레이 교체 절차](20260927_SRE_Relay_갱신절차.md)에 따라 기존 이미지와 원복 경로를 확보하고 새 이미지를 검증합니다. 기존 RBAC와 Secret을 유지합니다.
3. `infra/k8s/backup-automation/backup-tail-observer.{service,timer}.tmpl`의 `@REPO_ROOT@`를 실제 저장소 절대 경로로 바꾸고 사용자 유닛 `personal-server-backup-tail-observer.service`와 `personal-server-backup-tail-observer.timer`로 설치합니다. 사용자 daemon-reload 뒤 신규 timer만 활성화합니다. 기존 백업 timer와 서비스는 변경하지 않습니다.
4. 관측기의 `--publish`는 기존 제한된 `sudo -n k3s` 경로로 `monitoring/sre-telegram-relay-state` ConfigMap의 `data.backup_tail_v1` 한 필드만 병합합니다. 원문 로그는 저장하지 않습니다. 5분 간격으로 관측 시각이 갱신되고 차량과 순차 백업의 당일 기록도 확인되면 같은 ConfigMap의 `data.backup_daily_from`만 KST 시작일(`YYYY-MM-DD`)로 병합합니다. 기존 상태 전체를 덮어쓰지 않습니다.
5. 활성화 후 릴레이와 Portal 상태, 관측 시각, `daily_backup_check_failed`와 `daily_backup_delivery_failed` 로그를 확인합니다. 시험을 위해 운영 백업을 중지하거나 실제 증적을 조작하지 않습니다.
6. 원복 시 `backup_daily_from` 키만 제거하고 신규 timer만 중지·비활성화합니다. 필요하면 기존 릴레이 이미지로 되돌립니다. 기존 전송 기록과 백업은 보존합니다.

## 서비스를 유지하는 PVC 백업

매일 02:30 KST에 시작하는 순차 백업은 서비스별로 읽기 전용 볼륨에서 임시 작업 공간으로 사본을 만듭니다. 각 서비스의 복원 시각은 다릅니다. 백업을 위해 앱을 중지하거나 쓰기 차단을 강제하지 않습니다.

| 서비스 | 일관성 확인 |
|---|---|
| Portal | 기존 온라인 모드로 파일과 상태 DB를 함께 보존합니다. |
| 책·유튜브 메모 | SQLite 온라인 백업 API로 커밋된 내용을 독립 DB에 복사합니다. 인증 상태와 기존 배포 사본이 복사 중 바뀌면 실패합니다. |
| 뉴스 | 수집 진행 여부와 전체 파일 목록·크기·변경 시각·파일 식별자를 대조합니다. 복사 도중 바뀌면 2초 간격으로 최대 6회 시도합니다. 활성 SQLite 저널이나 WAL 등 안전성을 보장할 수 없는 상태는 거부합니다. |

운영 템플릿은 메모 두 종류와 뉴스에 `--go --online`을 명시합니다. 실패해도 앱을 내리는 방식으로 자동 전환하지 않습니다. 기존 암호화와 Google Drive 업로드, 다시 내려받은 사본의 격리 복원·무결성 검사, 보관 정책을 유지합니다. 백업으로 인한 뉴스 지표 공백을 줄이는 변경이며 네트워크·호스트·수집 장애까지 막지는 못합니다.

[실행 조건과 복구](../infra/k8s/README.md#서비스별-pvc-백업-운영-목표-상태)를 확인하세요. 다음 정기 실행에서는 서비스별 완료 기록, 백업 전후 Pod 교체 여부와 뉴스 원본 관측을 대조합니다. 09:10 KST에 보존하는 전날 UTC 파일에는 당일 새벽 백업 구간이 포함됩니다.

## N100 알림 자체 점검

매일 04:20 KST에 N100의 [독립 점검 작업](../infra/k8s/sre-telegram/daily-check.yaml)이 한 번 실행됩니다. 노트북은 필요 없습니다. 상태가 정상이면 작업 로그만 남깁니다. 최근 성공 7건과 실패 3건을 보관하며, 성공은 점검 처리가 끝났다는 뜻입니다. 구체적인 결과는 로그의 `issues`를 확인합니다.

| 점검 | 판정 |
|---|---|
| 백업 7종 | 당일 실행 기록 7종을 확인합니다. 09:00 전에는 전날 주간 집계 항목을 전날 발송 기록과 대조하며, 전날 발송이 없으면 7종 정상으로 기대합니다. 09:00 이후 수동 점검은 당일 집계를 사용합니다. 누락·확인 불가가 기존 발송 기록과 일치하면 같은 경고를 반복하지 않습니다. |
| 정상 알림 | Portal·책·유튜브·뉴스의 당일 완료 시각과 실행별 전송 ID, 집계 기준일의 7종 전체 정상 보고 날짜를 대조합니다. 복구 전송 기록이 일치하면 제외합니다. |
| 릴레이 | 내부 `/healthz` 응답을 검사합니다. 응답 실패 시 점검 작업이 기존 Telegram 봇으로 직접 전송을 시도합니다. |
| 관측 원본 | 가장 최근에 끝난 UTC 날짜의 파일을 대상으로 검증 성공·최근 15분 이내 검증·미확인 누락·결측을 읽습니다. 소량 누락은 `minor`, 09:45 전 직전 파일만 보이면 `pending`으로 기록합니다. 04:20에는 당일 새벽 백업 시간대가 아직 포함되지 않습니다. 09:10 보존 후 누락은 기존 경보가 담당합니다. |

이상은 한 메시지로 합칩니다. 정상 메시지 발송 여부는 릴레이에 저장된 전송 기록 기준입니다. 전송 직후 기록이 유실된 경우나 휴대폰 수신 여부는 판별할 수 없습니다. N100·K3s 중단, 외부 통신 또는 공용 봇 장애 시 점검 실행이나 통지가 불가능할 수 있습니다. Telegram 전송 실패 시 작업은 실패로 남습니다. 이 작업은 백업을 다시 실행하거나 Drive 자료를 변경하지 않습니다.

## 장애 알림과 복구

정상 요약은 월요일에 한 번 보냅니다. 매일 백업과 매월 점검은 그대로 실행합니다. Portal·Book·YouTube·Crawler의 성공이나 변경 없음, 월간 점검의 정상 결과는 개별 발송하지 않습니다. 전송한 이상 건은 대상별로 미해결 상태를 저장하고 다음 정상 결과를 한 번 알립니다. 기존 7종 누락 점검과 장애별 복구 알림은 독립적으로 유지합니다.

무발송은 전송 영수증을 만들지 않습니다. 과거 정상 메시지를 확인하던 `notification-followup-verification.py` 대신 정기 작업 결과와 주간 집계를 대조합니다. 전환 시 현재 이상 보고가 마지막 전송 기록과 일치하면 재발송 없이 복구 추적을 이어갑니다. [뉴스 관측 경고 기준](slo-baseline.md#실패-job-이력과-최신-관측-결측-판정)을 함께 확인합니다.

| 신호 | 감지 방식 | 알림 |
|---|---|---|
| Portal 공개 접속 장애 | [HetrixTools](public-uptime-monitor.md#hetrixtools-portal-감시) 3개 지역에서 1분마다 Portal만 점검 | 장애 판정·복구 시 Telegram 알림. 반복 발송 꺼짐 |
| 공개 주소 장애 | GitHub Actions 공개 주소 5곳 점검(5분 간격 예약, 지연 가능) | Telegram 장애·복구 전환 시 1회. N100 알림과 중복 가능 |
| N100 기반 구성요소 이상 | `personal-server-autostart`의 Supervisor가 Daemon을 단일 관리하고, Daemon이 3분 간격으로 WSL·K3s·Portal·NodePort·Tunnel 점검 | Tunnel 장애 알림 전송 성공 뒤 정상 복구 전환 시 Telegram 각 1회 |
| K3s·노드·워크로드 이상 | Prometheus Alertmanager → SRE relay | Telegram |
| Portal PVC 백업·복원 검증 | 02:30 순차 실행기의 소유 K3s Job·증적·순차 상태 | Telegram SRE relay |
| 차량 DB 백업 실패·누락 | 차량 완료journal·복원 증적 및5분 모니터 | 기존 Alertmanager→SRE relay. 실제 단말 수신은 별도 확인 |
| Compose 컨테이너 이상 | HomeOps 진단·제한형 복구 | 관리자 상태·필요 시 Telegram |
| 뉴스 수집 지연·연속 실패 | Prometheus `NewsCollectionStale` | SRE relay → Telegram |
| 거래 수집 | MT4 원본 갱신 지연과 거래 결과지 서버 반영 지연을 별도로 관측 | SRE relay → Telegram에서 두 원인을 구분해 알림 |
| 서비스별 정기 백업 | 서비스별 백업·복원 증적과 순차 작업 상태를 점검 | 실패·미실행·확인 불가 및 이후 복구 통지 |
| 월간 SRE 점검 | 매월 1일 03:30 KST, 백업 증적·격리 복구·일별 SLO 자료 집계 | 실패·판정 보류와 이후 복구만 Telegram으로 통지합니다. [월간 점검 기준](../infra/k8s/README.md#월간-sre-통합-점검-자동화) |

### N100 재부팅 전후 확인

매일 02:30 KST에 백업 7종을 한 번에 순차 실행합니다. 2026년 12월 15~28일 N100의 마지막 HomeOps 작업 종료 시각은 02:43:04~02:46:55였습니다. 04:20 자체 점검과 09:00 이후 완료 기록 대조은 업로드를 다시 실행하지 않습니다. 09:10 관측 원본 보존은 UTC 날짜가 끝난 뒤 전날의 표본을 저장합니다.

N100의 Windows 업데이트는 운영자가 직접 관리합니다. Windows Update 서비스의 시작 유형과 자동 설치 정책은 별개입니다. [Microsoft 정책 안내](https://learn.microsoft.com/en-us/windows/deployment/update/waas-wu-settings)의 `NoAutoUpdate` 값을 1로 설정하면 자동 업데이트가 꺼집니다. 다시 기본 정책으로 되돌릴 때는 원래 값이 없었는지 확인한 뒤 해당 값만 제거합니다. 보안 업데이트를 정기적으로 확인하고 새벽 백업을 피해서 설치합니다.

N100의 프로젝트 루트에서 아래 두 명령을 각각 재부팅 전과 복구 후에 실행합니다. 둘 다 재부팅을 요청하거나 Telegram을 발송하지 않습니다.

```powershell
.\scripts\windows-bootstrap.ps1 -PreRebootCheck
.\scripts\windows-bootstrap.ps1 -PostRebootCheck
```

- 재부팅 전에는 02:00~04:00 KST와 백업 진행 중이거나 상태를 확인할 수 없는 경우 재부팅 요청을 보류합니다. 순차 4종의 해당 회차 성공과 잠금, 후속 서비스의 유휴 상태, 실행 중인 백업 작업을 확인합니다. 후속 3종의 당일 성공 여부는 기존 7종 점검이 판정합니다.
- Windows 감시기가 긴급 재부팅을 요청하기 직전에 같은 검사를 수행하고 원래 장애가 남아 있는지도 확인합니다. 비활성화된 긴급 재부팅 작업을 켜지 않습니다. 이 검사는 검사 이후 시작한 작업이나 Windows 업데이트, 직접 실행한 재부팅을 차단하지 않습니다.
- 기동 후에는 앱 6개의 준비 상태, 저장소 6개의 연결, Docker 컨테이너 5개, 백업 관련 타이머 3개, 포털 외부 응답, MT4 프로세스를 확인합니다. 데이터 내용의 무결성은 백업 격리 복원으로 별도 확인합니다. 감시기 시작 및 WSL 복귀 감지 후 두 번 연속 문제가 남으면 기존 Telegram으로 한 번 알림을 시도합니다. 정상일 때는 로컬 기록만 남깁니다.
- WSL 복귀 중에는 최대 24회, 5초 간격으로 로컬 경로를 확인합니다. 정상 상태의 작업 확인은 15초, 전체 점검은 3분 간격을 유지합니다. Docker와 K3s는 병렬 기동합니다. 스택 기동 실패 후 초기 대기 시간은 5초, 10초, 15초로 줄이고 기존 최대 시도 횟수와 총 대기 예산은 유지합니다.
- 이전 독립 서비스 `personal-server-postboot-recovery.service`는 포털 응답이 지연되면 K3s 전체를 재시작할 수 있습니다. Docker·K3s 자체 부팅과 Windows 감시기를 확인한 뒤 이 중복 서비스의 부팅 등록만 해제합니다. Windows 자동 로그인 및 MT4 실행 예약은 변경하지 않습니다.

N100 자동복구는 Windows 시작 시 Supervisor를 하나만 실행하고, 초기 준비 및 복구 확인 후 Daemon을 하나만 시작함. Daemon이 비정상 종료되면 Supervisor가 15초 뒤 재기동하며, 60초 안에 3회 연속 종료되면 60초 backoff를 적용함. Tunnel은 NodePort·서비스·프로세스·공개 health를 함께 확인하고, NodePort 장애는 Tunnel 알림·복구로 오분류하지 않음. 같은 구성요소가 2회 연속 비정상일 때만 승인된 제한 복구를 시도하고, 구성요소별 시도 횟수를 최대 3회로 제한함. Supervisor의 host metrics 기록 실패는 감시 기동을 막지 않지만, 상태 기록을 저장하지 못하면 중복·무한 복구를 막기 위해 추가 복구를 중단함. K3s가 이미 실행 중이면 재시작하지 않으며, Portal PVC·Secret·운영 데이터·Caddy·Tunnel ingress는 수정하지 않음.

N100 감시기는 Tunnel 장애의 최초 전환에 직접 Telegram 장애 알림을 1회 시도함. 전송이 성공한 상태에서만 정상 복구 전환을 Telegram으로 1회 알리며, 전송 실패 시 다음 점검에서 장애 알림을 재시도함. GitHub Actions의 외부 점검은 독립 보완 경로이므로 같은 장애에 대한 Telegram 알림은 중복될 수 있음. N100 전원·네트워크·WSL 자체가 동작하지 않는 경우에는 N100 감시·직접 알림·자동복구를 보장할 수 없음. Telegram 자격 증명은 Windows 자격 증명 관리자에만 보관하며 문서·로그·상태 파일에는 기록하지 않음.

Telegram API 전송 성공과 사용자 단말 수신은 각각 기록함. 운영 보고의 예시는 [프로젝트 README](../README.md#텔레그램-운영-보고)를 참고함.

공개 상태 Telegram 알림의 Secret 설정과 수동 점검은 [공개 상태 Telegram 알림](public-uptime-monitor.md)을 따름.

HomeOps 실행기는 Docker socket을 제한된 allowlist 진단·재시작에만 사용함. Portal 관리자 비밀번호는 실행기 통신에 재사용하지 않으며, 운영자가 사전 설정한 `HOMEOPS_EXECUTOR_SHARED_SECRET`이 비어 있으면 Portal과 실행기 모두 HomeOps 요청을 fail-closed 처리함. 값은 Git·문서·로그·상태 파일에 기록하지 않음.

### HomeOps 공유 인증 확인·제한 구성

`infra/k8s/tools/homeops-auth-configure.py --check`는 기존 Portal Secret·양측 환경·인증된 진단을 읽기 전용으로 확인함. 미설정은 `NOT_CONFIGURED`, 실행기 재동기화 필요는 `EXECUTOR_SYNC_REQUIRED`로 구분함. 실제 구성은 대상·동작에 대한 운영 승인과 PR CI를 통과한 정확한 커밋을 확인한 N100에서만 수행함.

```bash
python3 infra/k8s/tools/homeops-auth-configure.py --check
# 아래 명령은 별도 승인된 운영 적용 단계에서만 실행함.
python3 infra/k8s/tools/homeops-auth-configure.py --go --expected-commit "$(git rev-parse HEAD)"
```

기존 Portal Secret을 인증 원본으로 사용하며 다른 키를 보존함. 실행기 기존 이미지·Compose 파일·네트워크·환경·관리 대상 3개와 Portal 단일 writer를 대조함. 실패 시 이번 작업의 변경만 조건부 원복하며, 원복 중 동시 변경을 발견하면 덮어쓰지 않고 수동 확인을 요구함. 진단은 읽기 전용이며 관리 재시작 POST는 검증에 사용하지 않음.

일반 Docker restart에는 인증 환경값이 유지됨. 후속 승인으로 `scripts/homeops-auth-run.py`를 `windows-bootstrap.sh` 및 `deploy-n100.sh`의 `k3s`·`cutover` 실행기 생성 경로에 연결함. 기존 Portal Secret의 필수 참조·키를 조회하고 Compose 자식 환경에만 공급함. Portal Ready는 요구하지 않지만 Kubernetes API 조회는 필요함. 조회 실패·인증 누락·잘못된 참조·상속 환경의 인증 불일치 시 생성 전에 중단함. 키 생성·회전·Secret 수정은 수행하지 않음.

지원 명령은 `config --quiet` 및 명시된 관리 대상의 `up`으로 제한함. 비밀값을 출력할 수 있는 `config` 렌더링·`exec` 등은 허용하지 않으며 자식 출력도 캡처하여 고정 결과 코드만 표시함. 실패 시 Secret 참조와 읽기 권한을 확인한 뒤 동일 승인 범위에서 재실행함. 도구가 새 권한을 생성하거나 자동 재시도하지 않음.

직접 실행하는 일반 `docker compose`, legacy `compose` 모드, `portal-cutover.sh`의 writer 전환은 자동 공급 대상이 아님. 해당 경로는 별도 운영 절차·승인을 확인해야 함. 전체 bootstrap·공식 수동 배포는 기존 이미지 선택·다른 서비스 재생성 동작도 포함하므로 실행기 단독 검증 명령으로 사용하지 않음. 실서버 검증은 기존 이미지·Compose 파일·프로젝트를 보존한 실행기 1개 재생성으로 한정함. 실제 호스트 재부팅은 미수행임. Kubernetes Secret 암호화·접근 정책의 추가 검증은 별도 작업임.

## 운영 경계

[자동 재공급 운영 검증](reviews/20261006_기능실패경계_N100운영적용결과.md#8-homeops-인증-자동-재공급): 부모 인증값 없이 기존 이미지의 실행기 1개를 재생성하여 실제 진단·403 거부·보호 상태·외부 health 15/15를 확인함. Secret·Portal은 변경하지 않았으며 실제 호스트 재부팅 검증을 대체하지 않음.

- Portal은 평상시 K3s 1개, 승인된 제한 롤링 교체 중 최대 2개로 실행함. 공유 세션·쓰기 조정·온라인 snapshot 검증 범위이며 일반 다중 writer 확장이 아님. Compose Portal과 동시에 실행하지 않음.
- K3s Portal 전환·rollback·PVC 작업은 `infra/k8s/tools/portal-cutover.sh`의 명시적 운영 절차만 사용함.
- 자동 배포는 `crawler-worker`, `youtube-memo`, `book-memo`, `car-care-worker`의 허용된 변경을 분류함. 현재 K3s runtime state의 `crawler-worker`, `book-memo`, `youtube-memo`는 Compose 안전 배포에서 `safe_cd_skip_k3s_service`로 생략되며, 실제 Compose 배포 대상은 `car-care-worker`임.
- Caddy, Cloudflare Tunnel, K3s Secret·PVC, `.env`, `data/`, Portal은 자동 배포에서 제외함.
- Trivy filesystem/config 검사는 HIGH·CRITICAL 결과를 CI 차단 기준으로 사용함.

## K3s 애플리케이션 이미지 교체 절차

K3s 애플리케이션의 런타임 이미지만 교체하는 운영 절차임. 지원 대상은 `portal-web`, `crawler-worker`, `book-memo`, `youtube-memo`, `trade-results`임. 실제 적용은 서비스별 별도 승인 후 운영자가 수행함. 검증된 이미지 digest·소스 커밋·archive 체크섬을 배포 증적에 기록하며 비밀값과 사설 주소는 제외함.

1. Windows 개발 노트북의 WSL에서 Linux AMD64 OCI 아카이브를 생성함. Portal·뉴스·책·유튜브는 `k3s-app-image-build.sh` 또는 `build-verified-image.py`, 거래는 `build-verified-image.py`를 사용함. 커밋에 대응하는 고정 태그와 아카이브 SHA-256을 확인함.
2. 승인된 이미지 반입은 `k3s-app-image-import.sh --go`로 수행함. 아카이브와 SHA-256을 검증하고 출력된 다이제스트 참조를 교체 도구에 전달함.
3. `k3s-app-upgrade.sh --check`으로 Deployment readiness, Service·Endpoint, 반입된 Linux AMD64 이미지와 현재 앱의 health를 읽기 전용으로 확인함.
4. 대상 앱의 교체 승인 범위에서 `k3s-app-upgrade.sh --go`를 실행함. `--expected-current-image`가 실제 운영 다이제스트와 일치할 때 patch함.
5. rollout과 앱의 health를 확인한 뒤 `--check`을 다시 실행함. 공개 health 검사 대상은 10초 간격 3회 모두 HTTP 200이어야 함.

대상 rollout 또는 health 검증 실패 시 도구는 직전 immutable digest로 **1회만** rollback을 시도함. 이는 완료된 전환 이력이며 새 이미지의 rollback 호환성을 자동 보장하지 않음. rollback 실패·상태 불확실·두 번째 시도 필요 상황에서는 자동 재실행하지 않고 운영자가 상태를 확인한 뒤 별도 판단함. 이 절차는 Deployment의 컨테이너 이미지 외에는 변경하지 않으며 PVC, Secret, Caddy, Cloudflare Tunnel, Docker Compose를 생성·수정·삭제·재기동하지 않음.

YouTube와 거래 이미지는 `python3 infra/k8s/tools/build-verified-image.py --app <youtube-memo|trade-results> --revision <검증한 전체 커밋> --output <경로>.oci.tar`로 만들 수 있음. 출력 옆 JSON의 이미지 태그와 아카이브 SHA-256을 반입 도구에 전달하고, 반입 결과의 다이제스트 참조를 `--check` 및 `--go`에 사용함. 이 두 서비스는 `Recreate`, 단일 writer, 기존 Bound PVC, 반입된 원복 이미지를 사전 확인함. 거래 앱은 현재 및 새 이미지의 내부 `/ready`도 확인함. 기존 원장의 복제본에서 신·구 버전 호환성을 먼저 대조함. `/ready`가 없는 과거 버전으로 돌아가야 하면 이미지와 프로브를 함께 변경하는 [거래 복구 절차](20261203_N100_재구축_런북.md#거래-웹앱과-업로더-기동)를 따름. MT4 업로더·수집 감시기 이미지와 예약은 이 앱 교체에 포함되지 않음.

### 추가형 DB 변경·Compose 이미지 교체 시 확인 기준

- Book·YouTube의 `version`·`write_requests`, 차량의 `unknown_warnings_json`은 앱 초기화의 추가형 변경임. 교체 전에 SQLite online backup·quick_check·기존 컬럼의 행 수/내용 해시와 이전 이미지를 확보함. 이미지 원복은 새 컬럼·테이블 삭제나 DB 백업 덮어쓰기를 포함하지 않음.
- Windows bind에서는 0700/0600 지정이 실제 제한 권한으로 적용되지 않을 수 있음. 기존 운영 데이터 권한을 임의로 변경하지 않고, 검증된 tmpfs snapshot과 WSL 접근 제한 저장소 등 실제 제한 권한을 확인한 위치에 복원점을 보존함. 인증·OAuth 파일을 복제하지 않음.
- HomeOps·차량은 기존 Compose 파일·환경 값·권한·마운트·네트워크·port binding을 대조하고 대상만 교체함. HomeOps의 현재 관리 집합을 기본값으로 넓히지 않음. bridge 주소 변수의 기본값과 실제 기존 바인딩이 같다고 가정하지 않으며, Secret·내부 주소를 검사 로그나 신규 파일에 기록하지 않음.
- Docker ImageId는 저장 엔진에 따라 config digest와 다를 수 있음. archive 체크섬과 실제 manifest/config·RootFS 대조로 확인한 런타임 ID를 사용함. 배열 순서가 무의미한 환경·마운트 비교는 실제 값·중복 환경 이름을 검사한 뒤 정규화함.

후속 작업은 해당 시점의 증적을 현재 실행 상태로 가정하지 않고 다시 읽기 전용 점검함.

## Book Memo K3s 현재 운영 기준

- `books.len.pe.kr`의 확정 경로는 Cloudflare Tunnel → Caddy → K3s `book-memo` Service이며, K3s Pod만 production writer로 사용함. 중지된 Docker `book-memo`와 동시에 production write를 허용하지 않음.
- `/var/lib/personal-server/k3s-runtime-services.state`의 root 소유 runtime state marker에 `book-memo=k3s`를 유지함. 이 marker가 없거나 신뢰할 수 없으면 자동화가 Compose 기본값으로 해석할 수 있으므로, 배포·점검 전 root 소유·일반 파일·비쓰기 가능 권한과 값을 확인함.
- K3s Service의 정적 ClusterIP는 Git에 기록하지 않음. 코드와 운영 문서는 Service 이름·port 계약만 사용하며, 실제 주소는 실행 시 Kubernetes API로 조회함.
- `data/book-memo`, `data/book-memo.final-docker-*`, `data/book-memo.pre-k3s-*`는 롤백·증적 자산으로 보존함. 일상 정리·자동 배포·이미지 정리에서 삭제하지 않음.
- 정적 `infra/k8s/apps/book-memo.yaml`은 초기 준비용 sentinel manifest임. 현재 production Deployment·Service·PVC에 정적 `book-memo.yaml`을 재적용하지 않음.
- Docker Compose의 `book-memo` 서비스 정의는 검증된 롤백 자산으로 유지함. Caddy는 중지된 Docker rollback 컨테이너의 healthy 상태를 기다리지 않도록 `book-memo` Compose `depends_on`을 사용하지 않음.

## Book Memo K3s 전환 승인·검증

다음 절차는 아직 전환하지 않은 환경에서만 사용하는 과거 전환 절차임. 현재 K3s production writer를 다시 전환하거나 정적 `book-memo.yaml`을 재적용하는 데 사용하지 않음. Book Memo 전환 도구는 서비스별 사용자 승인 후 운영자가 수동으로 실행함. 정적 `book-memo.yaml`은 실행 불가 sentinel 이미지와 replica 0만 포함하므로 직접 적용하지 않음. 운영 적용·공개 경로 변경·자동 실행 활성화를 저장소 구현 완료와 구분하여 보고함.

준비·전환 순서는 다음과 같음.

1. 검증된 Linux AMD64 OCI 이미지를 `k3s-app-image-import.sh --go`로 반입하고, 성공 출력의 canonical digest 별칭을 다음 단계 입력으로 사용함. 2. 운영자가 기존 런타임 설정과 동일한 `book-memo-runtime` Secret을 사전 시딩함. Secret 값은 조회·출력·복제하지 않음. 3. 별도 승인 후 `book-memo-prepare.sh --go --image docker.io/library/personal-server-book-memo@sha256:<digest>`를 실행함. 이 도구만 importer가 등록·검증한 canonical immutable digest 별칭을 sentinel에 메모리에서 치환하고 PVC·Deployment·Service를 replica 0으로 생성함. 이미 정확히 준비된 세 리소스가 있는 경우에는 `--bind-existing --image ...`만 사용하여 리소스 생성·수정 없이 PVC 바인딩만 수행함. 두 모드는 함께 지정할 수 없음. `WaitForFirstConsumer` StorageClass에서는 PVC 바인딩만을 위해 동일 digest 이미지의 임시 비작성 Pod를 생성함. 이 Pod는 서비스 계정 토큰·환경 변수·Secret을 사용하지 않고, read-only PVC만 mount한 상태로 짧게 대기한 뒤 소유 label과 UID를 재확인해 삭제함. 앱 writer 기동·원본 데이터 읽기·데이터 복사는 수행하지 않음. 4. `book-memo-cutover.sh --check`으로 writer 부재·PVC·이미지·Deployment 계약을 읽기 전용 검증함. 5. 별도 전환 승인 후에만 `book-memo-cutover.sh --go`를 실행함.

준비 도구는 Docker·원본 데이터·Secret 값을 읽거나 변경하지 않으며 replica를 1로 올리지 않음. 임시 Pod는 server dry-run 결과에서 단일 컨테이너·init/ephemeral container 없음·lifecycle 없음·비작성 보안 계약을 먼저 검증한 뒤에만 실제 생성함. 생성 응답이 불확실하면 이름·소유 label·UID를 다시 확인한 경우에만 UID 사전조건 삭제를 시도하며, 그렇지 않으면 다른 Pod를 삭제하지 않고 복구 필요 상태로 중단함. 임시 PVC 바인딩 Pod가 Ready 또는 PVC Bound가 되지 않거나 소유권·UID가 달라지면 기존 PVC·Deployment·Service를 삭제하지 않고 중단함. `--go`는 기존 PVC·Deployment·Service 중 하나라도 있으면 중단하고, `--bind-existing`은 세 리소스의 안전 계약·replica 0·writer Pod 부재를 모두 확인한 경우에만 수행함.

| 모드 | 승인·수행 범위 | 검증·실패 처리 | 비고 |
|---|---|---|---|
| `--check` | 읽기 전용 사전 점검 | Compose health, K3s writer 부재, 반입된 digest 고정 AMD64 이미지, Bound PVC, Deployment 계약 확인 | 데이터 복사 없음 |
| `--prepare` | 사전 점검 및 Kubernetes server dry-run | 실제 리소스를 생성하지 않음 | `book-memo-prepare.sh --go` 적용 이후에만 사용 |
| `--go` | 별도 전환 승인 후 Compose 중지, 빈 PVC로 1회 복사, K3s writer 기동 | Compose 중지 재확인, 양쪽 SQLite `PRAGMA quick_check`, 전체 데이터 digest 일치, rollout 확인 | 실패 시 K3s 종료 확인 후 Compose 복구 |
| `--rollback` | 별도 롤백 승인 후 K3s 중지 및 Compose 복귀 | 양쪽 데이터가 같을 때만 복귀함. 데이터가 달라졌으면 K3s를 복구하고 실패함 | 신규 쓰기 이후 역방향 데이터 복사는 별도 승인 필요 |

네 가지 모드는 상호 배타적이며 중복 지정도 거부함. `--go`만 정방향 전환을 승인하며 `--rollback`은 독립적인 롤백 승인임. 모든 모드에서 `--source`, `--database`, `--image` 입력을 검증하며, 실제 데이터 위치와 이미지 digest 값은 문서·Git·로그에 기록하지 않음. Secret 키 이름은 `BOOK_MEMO_DB_PATH`, `ALADIN_TTB_KEY`, `DELETE_PASSWORD`, `APP_ENV`, `AUTH_RATE_LIMIT_STATE_PATH`이며 값은 사전 시딩 절차로만 관리함. 운영자는 DB 설정과 검증 대상의 일치 여부 및 runtime 쓰기 권한을 별도 확인함.

전환·롤백 동안 자동 복구·배포·다른 운영자의 writer 재기동이 개입하지 않는 유지보수 조건을 사전에 확인함. 전환 도구는 임시 데이터 검증 Pod만 생성·삭제하며 Secret을 조회·변경하지 않음. 복사 대상이 비어 있지 않으면 덮어쓰지 않음. 실패한 복사의 잔여 데이터는 보존하며 재시도 전 별도 검토가 필요함. `recovery_required` 실패 단계가 보고되면 자동 재실행하지 않고 writer 상태와 복구 가능 여부를 확인함.

공개 경로는 별도 승인·검증 대상이며 이 도구의 성공은 공개 서비스 전환 완료를 의미하지 않음. Secret·Portal·Caddy·Tunnel은 변경하지 않음. 적용 전후 독립 운영 검토, 서비스 수동 검증, 외부 health 검증은 실제 적용 승인 후 별도로 수행함.

## YouTube Memo K3s 현재 운영 기준

- `memo.len.pe.kr`의 확정 경로는 Cloudflare Tunnel → Caddy → K3s `youtube-memo` Service이며, K3s Pod만 production writer로 사용함. 중지된 Docker `youtube-memo`와 동시에 production write를 허용하지 않음.
- `/var/lib/personal-server/k3s-runtime-services.state`의 root 소유 runtime state marker에 `youtube-memo=k3s`를 유지함. 이 marker가 없거나 신뢰할 수 없으면 자동화가 Compose 기본값으로 해석할 수 있으므로, 배포·점검 전 root 소유·일반 파일·비쓰기 가능 권한과 값을 확인함.
- K3s Service의 정적 ClusterIP는 Git에 기록하지 않음. 코드와 운영 문서는 Service 이름·port 계약만 사용하며, 실제 주소는 실행 시 Kubernetes API로 조회함.
- Docker 원본 `data/youtube-memo`는 롤백·증적 자산으로 보존함. 일상 정리·자동 배포·이미지 정리에서 삭제하지 않음.
- 정적 `infra/k8s/apps/youtube-memo.yaml`은 초기 준비용 sentinel manifest임. 현재 production Deployment·Service·PVC에 정적 `youtube-memo.yaml`을 재적용하지 않음.
- Docker Compose의 `youtube-memo` 서비스 정의는 검증된 롤백 자산으로 유지함. Caddy는 중지된 Docker rollback 컨테이너의 healthy 상태를 기다리지 않도록 `youtube-memo` Compose `depends_on`을 사용하지 않음.
- K3s에서 새 쓰기가 발생한 이후에는 Docker를 단순 재기동하지 않음.

## 뉴스 수집 K3s 현재 운영 기준

**자동 보관 기간** · N100은 `NEWS_RETENTION_DAYS=2`를 사용합니다. 설정을 생략한 개발 환경의 기본값은 7일입니다. 새 기사는 수집 시각에 설정 일수를 더해 만료 시각을 정합니다. 기존 기사의 만료 시각과 파일함에 따로 저장한 기사는 화면 문구 변경으로 바뀌지 않습니다. [보관 기간 표시 수정](https://github.com/Len-Yoon/personal-server/pull/792)

2026-12-27 20:26(KST)에 K3s 뉴스 이미지만 교체했습니다. 교체 후 기존 데이터 볼륨과 설정이 그대로 유지됐고, [보관 뉴스](https://news.len.pe.kr/saved)에 `최대 2일`이 표시됐습니다.

- `news.len.pe.kr`의 확정 경로는 Cloudflare Tunnel → Caddy → K3s `crawler-worker` Service이며, K3s Pod만 production writer로 사용함.
- `/var/lib/personal-server/k3s-runtime-services.state`의 root 소유 runtime state marker에 `crawler-worker=k3s`를 유지함. marker가 없거나 신뢰할 수 없으면 HomeOps와 배포 자동화는 Docker 재기동을 fail-closed로 차단해야 함.
- K3s Service의 정적 ClusterIP는 Git·문서에 기록하지 않으며, 실행 시 Kubernetes API로 조회함.
- `data/crawler-worker`의 `news_archive.json`, `news_collection_status.json`, `news_summaries.sqlite3`은 Docker 롤백·증적 자산으로 보존함. 일상 정리·자동 배포·이미지 정리에서 삭제하지 않음.
- Docker Compose의 `crawler-worker` 서비스 정의와 중지된 Docker 컨테이너는 검증된 롤백 자산으로 유지함. K3s에서 새 수집 상태가 기록된 뒤 Docker `crawler-worker`를 다시 기동하지 않음.

아래 절차는 완료된 이전의 전환 기록임. 현재 K3s production writer를 다시 전환하거나 정적 manifest를 재적용하는 데 사용하지 않음.

1. Docker health와 K3s writer 부재를 확인하고, `news_archive.json`·`news_collection_status.json`을 포함한 데이터 디렉터리 구조를 검증함. 자동 배포·HomeOps 복구·다른 운영자의 수동 재시작이 전환 중 실행되지 않도록 유지보수 구간을 확보하고 진행 중 작업 종료를 확인함. 2. 새 HomeOps 이미지에 N100 override의 runtime state 디렉터리 read-only mount를 적용함. 이 단계는 `homeops-executor`만 `--no-deps`로 갱신하며 Caddy·crawler 전체 배포를 실행하지 않음. `/var/lib/personal-server`와 state 파일은 root 소유·group/other 쓰기 금지를 유지함. 디렉터리 mount로 파일의 원자적 교체도 실행 중 프로세스에 반영됨. 3. Docker crawler 중지 **이전**에 root 소유 runtime state marker를 `crawler-worker=k3s`로 갱신함. Books·YouTube 값은 유지함. 이 설정은 Docker를 중지하지 않으며 자동 재기동 대상에서만 제외함. 실행 중 HomeOps의 `allowed_services()`에서 crawler가 제외됨을 확인함. cutover `--go`는 이 제외 상태를 실제 컨테이너에서 조회할 수 없거나 crawler가 허용되면 Docker를 중지하기 전에 실패함. 4. Docker crawler를 중지해 scheduler와 HTTP writer를 함께 멈춤. 빈 PVC에 전체 디렉터리를 한 번만 복사하고 원본·PVC의 전체 디렉터리 SHA-256 digest를 비교함. SQLite 파일이 실제 존재하면 `quick_check`도 확인함. 5. digest가 일치할 때만 K3s Deployment를 replica 1로 확장함. rollout 이후 Docker 중지와 HomeOps 제외 상태를 다시 검증함. Docker가 재활성화되면 성공을 반환하지 않으며 두 writer를 멈춘 뒤 데이터가 같은 경우에만 Docker 복구를 허용함. 데이터가 달라졌으면 둘 다 중지하고 수동 판단이 필요함. 6. K3s Deployment rollout, Service·Endpoint·PVC readiness와 인증된 native metrics target을 확인함. Caddy upstream을 조회·검증하여 적용하고 Caddy 내부 health를 확인한 뒤 Tunnel의 뉴스 ingress를 Caddy 경로로 단일 전환함. 7. 외부 health 3회를 모두 확인하고 유지보수를 해제함. HomeOps는 매 작업과 Docker restart 직전에 marker를 재조회하며 K3s 소유 서비스를 제외함. marker 누락·오염·권한 이상 시 crawler·Books·YouTube Docker 재시작을 차단함. 전환 실패 후 Docker로 복구됐더라도 marker는 자동으로 compose로 되돌리지 않으며 데이터·writer 상태를 확인한 운영자가 결정함.

현재 K3s에서 새 수집 상태가 기록된 이후 Docker를 단순 재기동하는 rollback은 허용하지 않음. Docker와 PVC 데이터의 단일 source of truth가 다시 확인되지 않은 경우 데이터 분기 위험이 있으므로, 공개 경로만 즉시 되돌리거나 Docker writer를 재기동하지 않음. 향후 rollback은 별도 승인과 데이터 동등성 검증이 필요함.

## 뉴스 수집 관측성

`crawler-worker`는 수집 상태를 `/data/crawler-worker/news_collection_status.json`에 원자적으로 저장함. 상태 파일에는 시각과 실패 횟수만 기록되며 기사·URL·예외 원문·토큰은 포함하지 않음.

Crawler 관측성 manifest `infra/k8s/sre-telegram/crawler-news-observability.yaml`는 native `crawler-worker` Service를 선택함. 실제 ServiceMonitor·PrometheusRule 적용 상태는 이 전환 검증 범위에서 재확인하지 않았으므로, 알림 경로를 변경하기 전에는 아래 읽기 전용 명령으로 확인 필요함. 인증은 Secret의 `bearer_token` 키를 참조하며 값은 문서·Git에 기록하지 않음. `/internal/metrics`는 정확한 Bearer 인증이 없으면 404를 반환함.

시딩 계약은 monitoring namespace Secret `crawler-news-metrics`의 `bearer_token` 키와 crawler runtime의 `NEWS_METRICS_BEARER_TOKEN`에 동일한 승인된 값을 주입하는 것임. 값 자체는 이 문서·Git·로그에 기록하지 않음. 적용 대상은 새 `crawler-news-observability.yaml`의 `ServiceMonitor`와 갱신된 `prometheus-rule.yaml`임.

검증 순서:

1. crawler 상태 파일의 최근 시도·성공·실패 횟수를 확인함. 2. 인증된 내부 metrics 응답에 고정 지표만 노출되는지 확인함. 3. Prometheus에서 `NewsCollectionStale`의 수집·평가 상태를 확인함. 4. Alertmanager → SRE relay의 장애·복구 한국어 메시지를 확인함.

적용 전후 검증 명령은 다음 리소스와 키만 확인하며 Secret 값은 출력하지 않음.

```bash
kubectl -n monitoring get secret crawler-news-metrics -o jsonpath='{.data.bearer_token}' >/dev/null
kubectl -n personal-server get service crawler-worker -l app.kubernetes.io/name=crawler-worker
kubectl -n personal-server get endpointslice -l app.kubernetes.io/name=crawler-worker
kubectl -n monitoring apply --dry-run=client -f infra/k8s/sre-telegram/crawler-news-observability.yaml >/dev/null
kubectl -n monitoring apply --dry-run=client -f infra/k8s/sre-telegram/prometheus-rule.yaml >/dev/null
kubectl -n monitoring get servicemonitor crawler-news-observability
kubectl -n monitoring get prometheusrule sre-telegram-k3s-alerts
kubectl -n monitoring get servicemonitor crawler-news-observability -o yaml | rg 'crawler-worker|internal/metrics|bearerTokenSecret'
```

별도 승인 적용 절차:

```bash
kubectl -n monitoring apply -f infra/k8s/sre-telegram/crawler-news-observability.yaml
kubectl -n monitoring apply -f infra/k8s/sre-telegram/prometheus-rule.yaml
kubectl -n monitoring get servicemonitor crawler-news-observability
kubectl -n monitoring get prometheus -o name
```

적용 전 Secret key와 native `crawler-worker` Service·EndpointSlice, K3s Deployment·PVC readiness를 확인하고 값은 출력하지 않음. K3s writer가 준비되지 않았으면 ServiceMonitor를 적용하지 않음. 적용 후 `ServiceMonitor` 상태와 Prometheus target의 `crawler-worker` 및 `/internal/metrics` 수집 상태를 확인함.

롤백 시 crawler 직전 이미지를 복귀한 뒤 `ServiceMonitor`와 `NewsCollectionStale` 규칙만 제거함. 실제 적용·Secret 생성·배포는 별도 승인 필요함.

```bash
kubectl -n monitoring delete servicemonitor crawler-news-observability
kubectl -n monitoring patch prometheusrule sre-telegram-k3s-alerts --type=json -p='[{"op":"remove","path":"/spec/groups/0/rules/5"}]'
```

## Portal HTTP 관측성

Portal은 `/internal/metrics`에서 요청 수와 요청 지연시간 histogram만 Prometheus 형식으로 제공함. 지표 label은 `method`, 정규화된 route template, `status_code`만 사용함. raw path, query string, IP, 사용자 식별자, 인증정보, 요청·응답 본문, 예외 원문은 지표에 기록하지 않음.

`/internal/metrics`는 `PORTAL_METRICS_BEARER_TOKEN`과 일치하는 Bearer 인증이 없는 경우 404를 반환함. Portal NodePort는 Caddy를 통해 공개 경로로 전달될 수 있으므로, 내부 경로명만으로 비공개 경계가 성립한다고 간주하지 않음.

Prometheus 수집은 `infra/k8s/sre-telegram/portal-http-observability.yaml`의 `ServiceMonitor`를 별도 승인 후 적용함. 이 리소스는 `personal-server` namespace의 `app.kubernetes.io/name=portal-web` Service와 `http` port만 선택함. 인증은 monitoring namespace Secret `portal-http-metrics`의 `bearer_token` 키를 참조하며, 값은 문서·Git·로그에 기록하지 않음.

Kubernetes Secret은 namespace 간 공유되지 않음. 따라서 동일한 승인된 bearer 값은 다음 두 Secret에 운영자 절차로 각각 시딩해야 함.

| Namespace | Secret | Key | 사용처 |
|---|---|---|---|
| `monitoring` | `portal-http-metrics` | `bearer_token` | ServiceMonitor의 Prometheus scrape 인증 |
| `personal-server` | `portal-http-metrics` | `bearer_token` | Portal Pod의 `PORTAL_METRICS_BEARER_TOKEN` 환경변수 |

적용 전에는 두 namespace의 Secret key 존재 여부와 ServiceMonitor dry-run만 수행함. Portal Deployment에는 `personal-server/portal-http-metrics`의 `bearer_token`을 `PORTAL_METRICS_BEARER_TOKEN`으로 참조하는 환경변수만 추가함. 기존 `portal-web-runtime` Secret, Portal cutover, Caddy, Tunnel 변경은 별도 승인 범위임.

```bash
kubectl -n monitoring get secret portal-http-metrics -o jsonpath='{.data.bearer_token}' >/dev/null
kubectl -n personal-server get secret portal-http-metrics -o jsonpath='{.data.bearer_token}' >/dev/null
kubectl -n personal-server get service portal-web -l app.kubernetes.io/name=portal-web
kubectl -n monitoring apply --dry-run=client -f infra/k8s/sre-telegram/portal-http-observability.yaml >/dev/null
```

적용 후에는 일반 Portal 요청을 최소 1회 발생시킨 뒤 Prometheus target의 `portal-web` 수집 상태와 `portal_http_requests_total`, `portal_http_request_duration_seconds` 지표의 존재를 확인함. 초기 요청 전에는 HELP·TYPE 선언만 존재할 수 있음. 값에 인증정보 또는 식별 정보가 포함되면 즉시 적용을 중지하고 외부 노출 없이 원인을 검토함.

### 백업 보관 정책 보완 작업

백업 파일의 누적 용량을 제한하기 위해 최근 일별 7개·이전 4주 구간별 1개·더 오래된 지난 3개월 월별 1개를 보존하는 정책을 구현함. 보관 구간·최신 7개 안전 하한·원격 용량 사전 계산·운영 적용 단계는 [백업 보관 정책 보완](reviews/20261009_백업보관정책_보완.md)을 참조함.
