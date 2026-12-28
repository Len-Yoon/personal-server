# Personal Server V1

Intel N100 한 대에서 파일, 뉴스, 책·영상 메모, 차량관리와 자동매매 결과를 운영합니다. Windows에서는 MT4가 실행되고, WSL에서는 공용 Caddy와 K3s 웹 서비스가 돌아갑니다. [개인서버 홈](https://len.pe.kr/)

[운영 구조](#운영-구조) · [서비스 화면](#주요-기능과-화면) · [텔레그램 보고](#텔레그램-운영-보고) · [검증 기록](#검증)

<a name="운영-구조"></a>

## 🖥️ 운영 구조

[![N100 운영 구조. Cloudflare Tunnel과 Caddy를 거쳐 K3s 앱에 접속하며, MT4 거래 수집과 7종 암호화 백업을 수행합니다. HetrixTools·GitHub Actions 외부 점검과 N100 대체 점검, 내부 모니터링 및 Telegram 보고 경로를 표시합니다.](docs/images/n100-current-architecture.svg)](docs/images/n100-current-architecture.svg)

| 위치 | 담당 |
|---|---|
| Windows | 로그인 시 MT4 자동 시작, 읽기 전용 수집기가 청산 내역을 CSV로 내보냄, WSL 기동 지원 |
| WSL · 사용자 서비스 | Cloudflare Tunnel 커넥터, 새벽 백업 순서 제어 |
| WSL · Docker | 공용 Caddy, 차량관리, System Agent, HomeOps 실행기와 Docker API 프록시 |
| WSL · Kubernetes | Portal(서비스 허브·파일함·관리자·포트폴리오), 뉴스 허브와 뉴스 수집기, 책 메모, 유튜브 메모, 거래 결과지, MT4 예약 업로더와 수집 감시, Prometheus·Alertmanager·Grafana와 SRE 알림 릴레이 |
| 외부 보관 | 운영 데이터는 Google Drive에 암호화 백업. Windows 개발 노트북에는 암호화된 이전 자료가 있으며 별도 복구 사본은 확인 필요 |

공개 웹 요청은 **Cloudflare Tunnel → Caddy → 각 앱**으로 전달됩니다. 거래 결과지도 같은 Caddy를 사용합니다. MT4 청산 내역은 2분 간격의 예약 업로더가 K3s 내부에서 거래 서비스로 보냅니다. 차량 OAuth 콜백은 별도의 비공개 경로를 사용합니다. [공개 경로 상세](docs/cloudflare-tunnel.md)

<a name="주요-기능과-화면"></a>

## 🖼️ 주요 기능과 화면

아래 화면은 2026-12-27에 촬영했습니다. 공개 화면은 운영 사이트에서, 거래 분석·복기와 파일 목록·용량 분석은 동일한 앱을 격리해 예시 데이터로 촬영했습니다. 책·영상 목록은 개인 항목이 보이지 않도록 잘랐습니다. 이전 캡처에는 촬영 시점을 따로 표시했습니다. [화면별 출처](docs/images/README.md)

<details>
<summary>Portal · 서비스 허브</summary>

<br>

서비스를 한곳에서 열고 뉴스·책·영상의 전체 검색을 사용할 수 있습니다. 검색 결과가 없는 경우와 대상 서비스가 현재 응답 없음 상태인 경우를 구분합니다.

![Portal의 서비스 카드와 전체 검색](docs/images/current/portal.png)

</details>

<details>
<summary>포트폴리오 · 공개 소개 페이지</summary>

[포트폴리오](https://portfolio.len.pe.kr/)는 Portal에서 제공합니다. 경력과 개인 프로젝트를 소개하는 공개 페이지와 인증이 필요한 편집 화면으로 구성됩니다. 12월 27일 확인 당시 공개 페이지에는 준비 안내가 표시됐습니다.

![포트폴리오 공개 페이지의 준비 안내](docs/images/current/portfolio.png)

</details>

<details>
<summary>뉴스 허브 · 게시 기사와 수집 최신성</summary>

<br>

마지막 정상 수집 시각과 주제별 뉴스를 확인합니다. N100은 수집한 기사를 **2일(48시간)** 동안 자동 보관합니다. 날짜나 검색어로 조회하고 더 오래 볼 기사는 파일함의 개인 보관에 저장할 수 있습니다. [보관 기간 설정](docs/operations-reference.md#뉴스-수집-k3s-현재-운영-기준)

![뉴스 허브의 정상 수집 시각과 기사 영역](docs/images/current/news.png)

![보관 뉴스의 수집일·검색어 필터와 운영 보관 기간](docs/images/current/news-list.png)

</details>

<details>
<summary>책 메모 · 도서 검색과 목차 선택</summary>

<br>

외부 서점에서 책을 검색하고 목차를 골라 등록합니다. 책별 독서 진척도와 목차 상태, 메모·태그를 관리하며, 메모 변경 이력에서 이전 내용을 복구할 수 있습니다. 책장은 독서 상태·태그로 필터링하고 정렬할 수 있습니다. 즐겨찾기와 상단 고정은 브라우저별로 저장하며, 초기화해도 책과 메모는 유지됩니다.

![책 메모장의 검색·내보내기와 태그·독서 상태·정렬·즐겨찾기 필터](docs/images/current/books-library.png)

**목차 미리보기** · 2026년 12월 초 운영 화면

![운영 책 메모장에서 도서 목차를 미리 보고 항목을 선택한 화면](docs/images/current/books-toc.png)

</details>

<details>
<summary>유튜브 메모 · 영상 등록과 메모 관리</summary>

<br>

영상 링크로 메모장을 열고 메모·태그를 관리합니다. 메모 변경 이력에서 이전 내용을 복구하고 가져오기·내보내기를 사용할 수 있습니다. 목록은 태그나 즐겨찾기로 좁히고 정렬할 수 있으며, 즐겨찾기와 상단 고정은 현재 브라우저에서 관리합니다.

![유튜브 메모의 영상 등록·내보내기와 정렬·즐겨찾기 필터](docs/images/current/youtube-library.png)

</details>

<details>
<summary>거래 결과지 · MT4 청산 내역과 월별 순손익</summary>

<br>

청산 기록을 자동 수집해 월간 순손익·승률·최대 낙폭을 계산합니다. 한국시간 청산 시각 기준으로 요일·시간대별 성과를 나눠 보고, Profit Factor와 거래당 평균 순손익을 함께 확인합니다. MT4 원본 갱신 시각과 서버 반영 시각을 따로 표시하고 월별 CSV를 내려받을 수 있습니다.

청산 거래마다 복기 메모와 태그를 저장할 수 있습니다. 날짜·종목·매수/매도와 함께 복기 태그로 거래를 필터링합니다.

거래 기록 관리에서 기존 청산 기록을 숨기고 새 청산만 표시할 수 있습니다. 기록 복구를 누르면 숨겼던 거래와 복기도 다시 표시됩니다.

![실제 공개 거래 결과지의 비밀번호 로그인](docs/images/current/trades-login.png)

**월간 거래 분석** · 아래 분석·상세·복기 화면은 예시 거래 2건으로 촬영했습니다. 실제 계좌나 투자 성과가 아닙니다.

![예시 거래의 최대 낙폭, Profit Factor, 거래당 평균 순손익과 요일·시간대별 성과](docs/images/current/trades-monthly-analysis.png)

**거래 상세와 복기** · 예시 데이터

![청산일·복기 태그 조회와 청산 거래 상세 표. 예시 거래](docs/images/current/trades-detail.png)

[예시 거래 결과지 전체 화면](docs/images/current/trades-dashboard.png)

![예시 거래의 복기 메모와 태그 편집](docs/images/current/trades-review.png)

</details>

<details>
<summary>파일함 · 인증과 파일 관리</summary>

<br>

파일함은 Portal의 인증 기능을 거쳐 사용합니다. 파일 업로드, 검색, 이동과 휴지통 복원을 지원합니다. 업로드 응답이 끊기면 **저장 확인·재시도**로 저장 여부를 먼저 확인할 수 있습니다. 파일 목록과 검색 결과에서 이미지, PDF, UTF-8 텍스트를 다운로드 전에 미리 볼 수 있습니다.

파일함의 **용량 분석**에서는 폴더별 사용량, 큰 파일 순위, 크기와 SHA-256 내용 해시가 같은 중복 후보를 조회할 수 있습니다. 검사 한도에 걸리면 화면에 미완료 상태가 표시되며, 분석은 읽기 전용입니다.

![현재 공개 파일함 인증 화면](docs/images/current/files-login.png)

**파일 목록과 용량 분석** · 예시 파일만 담은 격리 환경입니다.

![파일 검색·업로드와 폴더 목록](docs/images/current/files-list.png)

![파일함의 폴더별 사용량과 큰 파일·중복 후보](docs/images/current/files-analysis.png)

**PDF 미리보기** · 2026년 12월 초 운영 파일함에서 촬영용 문서를 열었습니다.

![운영 파일함에서 촬영용 PDF를 열어 본 화면](docs/images/current/files-preview.png)

</details>

<details>
<summary>관리자 · System Agent와 HomeOps</summary>

<br>

Portal의 관리자 화면에서 서버 자원, 서비스 상태와 백업·복원 증적을 확인합니다. 서버 상태는 내부 System Agent에서 읽고, 승인된 운영 작업은 내부 HomeOps 실행기가 처리합니다.

![현재 공개 관리자 진입 화면](docs/images/current/admin-login.png)

**관리자 상태와 백업 증적** · 2026년 12월 초 운영 화면입니다. 표시된 수치는 촬영 당시 값입니다.

![운영 관리자 화면의 서버 자원과 서비스 상태. 내부 식별 정보 가림](docs/images/current/admin-dashboard.png)

[운영 화면의 서비스별 백업·격리 복원 시각](docs/images/current/admin-backups.png)

</details>

<details>
<summary>차량관리 · 운행·정비 알림</summary>

<br>

차량 운행·주행거리·소모품 상태는 텔레그램에서 확인합니다. 아래 운영 보고 섹션에서 기존 차량관리 수신 화면을 볼 수 있습니다.

</details>

<a name="텔레그램-운영-보고"></a>

## 🔔 텔레그램 운영 보고

텔레그램으로 장애와 복구를 알리고 정상 운영은 월요일 주간 보고로 요약합니다. HetrixTools가 1분마다 Portal을 점검하고 GitHub Actions가 공개 서비스 5곳의 상태와 기능을 점검합니다. 내부 서비스와 수집 상태는 Prometheus·Alertmanager와 SRE 알림 릴레이가 확인합니다. [장애 알림·보고 경로](docs/operations-reference.md#장애-알림과-복구)

<details>
<summary>운영 알림 · 장애 감지와 복구, 백업 및 월간 점검</summary>

<br>

| 알림 종류 | 확인할 내용 |
|---|---|
| 공개 서비스·터널 상태 | 공개 서비스의 장애·복구 전환. HetrixTools, GitHub Actions, N100 터널 감시기가 각각 알리므로 같은 장애의 알림이 겹칠 수 있습니다. |
| 내부 서비스·수집 상태 | 뉴스 수집 지연과 관측 원본 검증 지연. 거래 결과지는 MT4 원본 갱신 지연과 서버 반영 지연을 구분합니다. |
| 정기 백업·복원 검증 | 개별 성공 메시지를 생략하고 매일 09:00 KST부터 7종의 완료 기록을 확인합니다. 누락·실패와 이후 복구를 알리며 모두 정상인 날에는 별도 일일 메시지를 보내지 않습니다. [판정 기준](docs/operations-reference.md#백업-7종-완료-점검과-telegram-알림) |
| 알림 자체 점검 | N100이 매일 09:20 KST에 백업 7종과 발송 이력, 릴레이 응답, 관측 원본을 확인합니다. 정상일 때는 기록만 남깁니다. [점검 범위](docs/operations-reference.md#n100-알림-자체-점검) |
| 장애 복구 보고 | Alertmanager 복구 메시지에서 발생·복구 시각, 소요 시간과 발생 당시 추정 원인을 확인합니다. |
| 주간 운영 보고 | 월요일 오전 9시 10분(KST) 이후 Portal 관측 가용률, 백업 7종, 저장된 경고와 복구, 자원 사용량을 보고하도록 설정했습니다. 2026-12-28 첫 정기 발송 기록을 확인했습니다. [집계 기준과 예외](docs/operations-reference.md#주간-운영-보고) |
| 관측 공백 | 뉴스 지표가 5분 연속 비거나 하루 누적 5개 이상 빠지면 알립니다. [원본 보존과 예외 기준](docs/slo-baseline.md#실패-job-이력과-최신-관측-결측-판정) |
| 월간 SRE 점검 | 이상·판정 보류와 이후 복구를 알립니다. 백업 증적, 격리 복구 훈련, 30일 관측 자료의 충족 여부를 확인합니다. 7일 대시보드만으로 월간 목표를 판정하지 않습니다. |

2026-12-02 수신한 관측 원본 알림에서는 **[장애 감지] 관측 원본 검증 실패 또는 지연**이 표시됐고, 5분 뒤 같은 대상에 **[복구 확인]**이 도착했습니다. [공개 상태와 알림 전달 확인 절차](docs/public-uptime-monitor.md)

</details>

<details>
<summary>차량관리 · 실제 텔레그램 수신 화면</summary>

<br>

![차량관리 텔레그램에서 받은 운행·정비 상태 보고 예시](docs/images/car-care-telegram-status.png)

[캡처 기록](docs/images/README.md#기존-촬영과-구성도)

</details>

<a name="검증"></a>

## ✅ 검증

개발 환경, CI, Python 기반 컨테이너는 Python 3.12를 사용합니다. 서비스별 의존성은 별도 가상환경에 설치합니다. 기존 3.11 환경이 있으면 해당 환경을 먼저 다른 위치에 보관하세요. 저장소 루트에서 다음 명령으로 테스트 환경을 준비하고 확인합니다.

```bash
python3.12 scripts/setup-local-test-venvs.py --go
python3.12 scripts/setup-local-test-venvs.py --check
python3.12 tests/run_service_tests.py --suite portal
```

### 최근 운영 검증

| 확인일(KST) | 결과와 범위 |
|---|---|
| 2026-12-27 | 공개 서비스 5곳의 `/health`에서 HTTP 200을 확인했습니다. 뉴스 보관 화면은 [실제 만료 설정](https://github.com/Len-Yoon/personal-server/pull/792)을 읽습니다. |
| 2026-12-27 | [Python 3.12 전환](https://github.com/Len-Yoon/personal-server/pull/788)과 [이미지 고정](https://github.com/Len-Yoon/personal-server/pull/789), [비루트 실행 권한 보완](https://github.com/Len-Yoon/personal-server/pull/790)을 반영했습니다. K3s 배포 8개와 Docker 서비스 3개에서 Python 3.12.15를 확인했습니다. [보안 검사 범위](docs/security-hardening.md) |
| 2026-12-27 | 새벽 백업은 이미지 교체 **이전**에 완료됐습니다. 새 이미지의 백업 템플릿과 실행 순서는 검증했고 정기 실행 결과는 별도로 확인해야 합니다. [운영 증적](docs/operations-reference.md#운영-상태-확인-기록) |

### 서비스 및 복구 검증 이력

현재 개발 장비는 Windows 노트북의 WSL입니다. 아래 Mac 기록은 이전 장비에서 수행한 격리 검증입니다. 현재 사용할 수 있는 독립 사본과 새 Windows·WSL 장비에서의 전체 복구는 [재구축 런북](docs/20261203_N100_재구축_런북.md)에서 구분합니다.

- 2026-12-21 [PR #769](https://github.com/Len-Yoon/personal-server/pull/769)을 재부팅 없이 적용했습니다. Portal·책·유튜브·거래 결과지의 공개 상태 확인은 각각 3회 성공했습니다. 실제 사이트에서 파일함 용량 분석, 책·영상 목록 관리, 거래 월간 분석을 확인했고 MT4 정기 수집이 이어졌습니다. [운영 검증 기록](docs/20260921_프로젝트보완_개발계획.md#서비스-사용-기능-보완--2026-12-21-n100-운영-검증)
- [서비스를 유지하는 PVC 백업](docs/operations-reference.md#서비스를-유지하는-pvc-백업)은 앱을 종료하지 않고 복원 가능한 사본을 만듭니다. 일관성을 확인할 수 없으면 해당 백업을 실패로 기록하고 알립니다.
- 매일 02:30 KST에 Portal → 책 메모 → 유튜브 메모 → 뉴스 → 차량 DB 순서로 백업합니다. 성공하면 거래 원장 → HomeOps 실행기 원장이 이어집니다. 2026-12-05 차량 백업의 업로드·복원 증적과 거래 원장·HomeOps의 후속 실행 성공을 확인했습니다. 2026-12-04에는 복기 호환 이미지로 거래 원장의 별도 Drive 백업과 격리 복원을 검증했습니다. [거래 원장 복구](docs/trade-results-recovery.md)
- 2026-12-04 N100에서 거래 복기와 파일함 미리보기를 검증했습니다. MT4 정기 재수집 후 복기가 보존됐고, Portal에서는 인증·이미지·텍스트·PDF 두 페이지 미리보기와 원본 다운로드를 확인했습니다. GitHub 공개 점검은 대상 5곳의 HTTP 200 응답을 확인했고, 뉴스 수집 경고는 별도 제목으로 표시됩니다. [공개 상태 알림](docs/public-uptime-monitor.md)
- 2026-12-06 거래 원장의 새 정기 백업을 Google Drive에서 받아 Mac에 격리 복원했습니다. 청산 14건·월별 집계·수집 상태와 시험 쓰기를 확인했습니다. 운영에서는 사용자가 기록을 숨겼다가 복구했고, 두 작업 이후에도 MT4 예약 수집이 이어졌습니다. [거래 원장 복구](docs/trade-results-recovery.md)
- Mac에서 실제 Drive 백업의 Portal·책·유튜브·뉴스·차량·거래 원장·HomeOps 실행기 데이터를 격리 복원했습니다. HomeOps 첫 사본은 운영 요청 기록 0건이었습니다.
- Mac에서 암호화 설정 사본을 복구하고 Caddy·Tunnel 규칙과 Windows 예약 작업 정의를 확인했습니다. 네트워크가 차단된 K3s에 운영 Secret 19개를 복원해 대조했습니다. 새 Windows·WSL 장비에서 전체 서비스를 기동하는 복구 훈련은 별도입니다.
- 과거 Hyper-V VM A/B·PostgreSQL 동기 복제와 전원 재기동 후 자동 복구 검증은 [VM 운영 기록](docs/n100-vm-operations.md)에 남겨뒀습니다.

<a name="빠른-상태-확인"></a>

## 🔎 빠른 상태 확인

**Portal 상시 감시** — [HetrixTools](docs/public-uptime-monitor.md#hetrixtools-portal-감시)가 도쿄·싱가포르·샌프란시스코에서 1분마다 `https://len.pe.kr/health`를 확인합니다. GitHub Actions 실행이 늦어져도 Portal 장애와 복구를 Telegram으로 알립니다.

[N100 재부팅 전후 확인](docs/operations-reference.md#n100-재부팅-전후-확인)에서 새벽 백업 보호 시간과 서비스 복구 점검 방법을 확인할 수 있습니다.

**개발 환경**은 [Windows 노트북의 WSL에서 열기](docs/n100-remote-development.md)에서 확인하세요. 운영은 N100에서 계속됩니다.

**운영 요약**은 [Grafana 대시보드](infra/k8s/README.md#운영-추세와-관측-공백-알림) 상단에서 확인합니다. 배포 가용성, 네 가지 PVC 백업 성공 후 경과 시간, 발송 대상 경고, Windows C: 여유 공간, 노드 CPU·메모리를 표시합니다. 7종 전체는 [서비스별 완료 증적](docs/operations-reference.md#백업-7종-완료-점검과-telegram-알림)에서 확인합니다. 알림이 없다는 사실만으로 성공을 판정하지 않습니다.

**GitHub 공개 점검**의 마지막 성공 실행이 시작된 지 20분을 넘었거나 성공 이력을 확인할 수 없으면 [N100 대체 점검](docs/public-uptime-monitor.md#n100-대체-점검)이 시작됩니다. 서버 밖에서 확인하는 HetrixTools의 Portal 감시는 유지합니다.

**자동복구**는 Portal이 계획 정지·배포 중이거나 이미 복구된 경우 재시작을 보류합니다. 터널 조치 전에도 내부 연결과 공개 응답을 다시 확인합니다. [자동복구 조건과 전원 점검](docs/public-uptime-monitor.md#자동복구-실행-조건)

**장애 진단**은 릴레이가 Alertmanager 경고를 전달할 때 최근 CPU·메모리·디스크 사용률과 재시작 수를 함께 표시합니다. 사용률 90% 이상 또는 15분 동안 컨테이너 재시작 증가량이 3회 이상이면 가능한 원인을 제시합니다. 조회 실패나 불충분한 표본은 확인 필요로 표시합니다. 추정만으로 서비스에 조치하지 않습니다.

**최근 7일 상태**는 [SLO 기준](docs/slo-baseline.md)에 따라 Grafana에서 확인합니다. N100의 Prometheus는 7일 또는 3GB 한도 중 먼저 도달한 기준으로 보관합니다. 관측이 끊긴 시간은 정상으로 간주하지 않습니다. 외부 접속은 HetrixTools의 Portal 기록과 함께 확인하세요.

**N100 운영 점검**은 [로그·백업 Pod·이미지 검사 안내](docs/ops-housekeeping.md)에서 확인합니다. 서비스 12개의 경고·오류 건수를 10분마다 모아 7일간 보관합니다. `ps-retention`은 14일이 지난 차량 백업 성공 Pod를 하루 최대 5개 정리합니다. 차량 자체 감시기의 실행 기록 정리는 [별도 기준](docs/operations-reference.md#차량-db-백업과-자동-보관)을 따릅니다. 백업 파일의 보존 기간은 그대로 유지합니다. 12월 27일 기준 N100의 주간 이미지 검사 타이머는 비활성 상태입니다. GitHub의 저장소 보안 검사는 별도로 실행됩니다.

**알림 묶음**은 Alertmanager에서 받은 경고를 발생과 복구로 나누고 같은 식별자의 중복을 제거합니다. 한 메시지에 최대 4건을 담고 전송에 성공한 묶음부터 기록합니다. 전송 직후 상태 저장이 실패하면 재시도 때 일부 알림이 중복될 수 있습니다. 서로 독립적인 감시 도구의 알림도 겹칠 수 있습니다.

**외부에서 서버 상태를 확인하려면** [Windows PowerShell로 공개 주소 5곳 점검하기](docs/public-uptime-monitor.md#외부-헬스-체크)를 따르세요. 노트북을 꺼도 GitHub Actions가 Portal·뉴스·유튜브 메모·책 메모·거래의 `/health`와 서비스별 기능을 점검합니다. Portal은 관리자 상태 응답, 거래는 로그인 이동과 로그인 화면, 나머지 세 곳은 `/ready`를 확인합니다. 5분 간격으로 예약되지만 실행이 늦어질 수 있으니 [최근 실행 시각과 결과](https://github.com/Len-Yoon/personal-server/actions/workflows/public-uptime-monitor.yml)를 함께 확인하세요.

WSL에서 Portal만 확인할 때는 다음 명령을 사용합니다.

```sh
curl --fail --silent --show-error https://len.pe.kr/health
```

이 명령은 Portal 공개 경로의 응답을 확인합니다. 백업 완료 여부와 수집 상태는 각 작업의 증적에서 확인합니다.

<a name="변경과-증적"></a>

## 📝 변경과 증적

기능 브랜치에서 검증하고 PR 검사가 통과하면 main에 병합합니다. CI는 변경 경로에 맞춰 검사 묶음을 선택하고, 공용 코드나 검사 범위가 불명확한 변경은 전체 검사를 실행합니다. 애플리케이션별 브라우저 검사와 백업 복원 검증도 변경 범위에 따라 실행합니다. 병합 검증 뒤에는 작업 브랜치를 정리합니다. CI 증적은 90일 보존하며 장기 보관이 필요한 자료는 별도 증적 저장소에 보관합니다. [작업 완료 절차](docs/codex-work-loop.md) · [증적 보관 기준](docs/agent-loop-evidence.md)

<a name="운영-문서"></a>

## 📚 운영 문서

- [N100 장애 시 재구축 런북](docs/20261203_N100_재구축_런북.md)
- [일상 운영 점검](docs/operations-reference.md#일상-상태-확인) · [metrics-server 이미지 유지·복구](infra/k8s/README.md#metrics-server-이미지-유지와-복구)
- [Cloudflare Tunnel·Caddy](docs/cloudflare-tunnel.md)
- [N100 자동배포 정책](docs/n100-github-auto-deploy.md)
- [거래 원장 복원 절차](docs/trade-results-recovery.md) · [HomeOps 실행기 원장 백업 절차](docs/20261203_HomeOps_독립백업_준비.md)
- [운영 문서 색인](docs/README.md) · [변경·검증 절차](docs/codex-work-loop.md)
