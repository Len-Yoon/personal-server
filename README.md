# Personal Server V1

Intel N100 한 대에서 파일, 뉴스, 책·영상 메모, 차량관리와 자동매매 결과를 운영합니다. Windows에서는 MT4가 실행되고, WSL에서는 공용 Caddy와 K3s 웹 서비스가 돌아갑니다. [개인서버 홈](https://len.pe.kr/)

<a name="운영-구조"></a>

## 🖥️ 운영 구조

[![N100 개인서버 운영 구조. Cloudflare Tunnel, Caddy, K3s와 Docker, MT4 수집 및 암호화 백업 경로](docs/images/n100-current-architecture.svg)](docs/images/n100-current-architecture.svg)

| 위치 | 담당 |
|---|---|
| Windows | MT4와 읽기 전용 청산 내역 수집기, WSL 기동 지원 |
| WSL · Docker | 공용 Caddy, 차량관리, System Agent, HomeOps 실행기 |
| WSL · Kubernetes | Portal, 뉴스 수집기, 책 메모, 유튜브 메모, 거래 결과지, 예약 업로더, 수집 감시와 관측 |
| 외부 보관 | 운영 데이터는 Google Drive에 암호화 백업. 재구축 설정과 인증 자료는 Mac에 암호화 보관 |

공개 웹 요청은 **Cloudflare Tunnel → Caddy → 각 앱**으로 전달됩니다. 거래 결과지도 같은 Caddy를 사용합니다. MT4 청산 내역은 2분 간격의 예약 업로더가 K3s 내부에서 거래 서비스로 보냅니다. 차량 OAuth 콜백은 별도의 비공개 경로를 사용합니다. [공개 경로 상세](docs/cloudflare-tunnel.md)

<a name="주요-기능과-화면"></a>

## 🖼️ 주요 기능과 화면

2026-12-04 운영 중인 서비스에 Chrome으로 접속해 직접 촬영했습니다. 거래 값, 개인 목록과 파일명 등은 공개 이미지에서 가렸습니다. PDF 미리보기는 실제 운영 파일함에서 촬영용 문서를 열어 찍었습니다. [이미지 안내](docs/images/README.md)

<details>
<summary>Portal · 서비스 허브</summary>

<br>

서비스를 한곳에서 열고 뉴스·책·영상의 전체 검색을 사용할 수 있습니다. 검색 결과가 없는 경우와 대상 서비스가 현재 응답 없음 상태인 경우를 구분합니다.

![Portal의 서비스 카드와 전체 검색](docs/images/current/portal.png)

</details>

<details>
<summary>뉴스 허브 · 게시 기사와 수집 최신성</summary>

<br>

마지막 정상 수집 시각을 확인하고 주제별 기사를 조회하거나 보관합니다.

![뉴스 허브의 정상 수집 시각과 기사 영역](docs/images/current/news.png)

![보관 뉴스의 날짜 검색과 기사 목록](docs/images/current/news-list.png)

</details>

<details>
<summary>책 메모 · 도서 검색과 목차 선택</summary>

<br>

외부 서점에서 책을 검색하고 필요한 목차와 메모를 저장합니다.

![공개 책 메모 화면의 검색과 가져오기·내보내기](docs/images/current/books.png)

![운영 책 메모장의 검색·내보내기와 책장 카드. 개인 항목 가림](docs/images/current/books-library.png)

![운영 책 메모장에서 도서 목차를 미리 보고 항목을 선택한 화면](docs/images/current/books-toc.png)

</details>

<details>
<summary>유튜브 메모 · 영상 등록과 메모 관리</summary>

<br>

영상 링크를 등록해 메모를 작성하고 가져오기·내보내기를 사용합니다.

![공개 유튜브 메모의 영상 등록 화면](docs/images/current/youtube.png)

![운영 유튜브 메모의 영상 등록과 저장 목록. 개인 항목 가림](docs/images/current/youtube-library.png)

</details>

<details>
<summary>거래 결과지 · MT4 청산 내역과 월별 순손익</summary>

<br>

청산 기록을 자동 수집해 월간 순손익·승률·낙폭을 계산합니다. MT4 원본 갱신 시각과 서버 반영 시각을 따로 표시하고 월별 CSV를 내려받을 수 있습니다.

청산 거래마다 복기 메모와 태그를 저장할 수 있습니다. 날짜·종목·매수/매도와 함께 복기 태그로 거래를 필터링합니다.

![실제 공개 거래 결과지의 비밀번호 로그인](docs/images/current/trades-login.png)

**월간 거래 분석**

![최대 낙폭, 평균 이익·손실, 종목별·방향별 성과. 거래 값 가림](docs/images/current/trades-monthly-analysis.png)

**거래 상세**

![청산일·복기 태그 조회와 청산 거래 상세 표. 거래 값 가림](docs/images/current/trades-detail.png)

[거래 결과지 전체 화면 원본](docs/images/current/trades-dashboard.png)

![운영 거래 결과지의 청산 거래 복기 편집 화면. 거래 식별 정보와 메모 가림](docs/images/current/trades-review.png)

</details>

<details>
<summary>파일함 · 인증과 파일 관리</summary>

<br>

인증을 통과하면 파일 업로드, 검색, 이동과 휴지통 복원을 사용할 수 있습니다. 파일함과 검색 결과에서 이미지, PDF, UTF-8 텍스트를 다운로드 전에 미리 볼 수 있습니다.

![현재 공개 파일함 인증 화면](docs/images/current/files-login.png)

![운영 파일함의 파일 선택과 미리보기 도구. 파일명 가림](docs/images/current/files-list.png)

![운영 파일함에서 촬영용 PDF를 열어 본 화면](docs/images/current/files-preview.png)

</details>

<details>
<summary>관리자 · System Agent와 HomeOps</summary>

<br>

System Agent는 서버 상태를 읽고, HomeOps는 승인된 운영 작업을 실행합니다. 두 구성요소는 관리자 기능의 내부 서비스입니다.

![현재 공개 관리자 진입 화면](docs/images/current/admin-login.png)

![운영 관리자 화면의 서버 자원, 서비스 응답과 Portal 백업 요약. 내부 식별 정보 가림](docs/images/current/admin-dashboard.png)

[운영 화면의 서비스별 백업·격리 복원 시각](docs/images/current/admin-backups.png)

</details>

<details>
<summary>차량관리 · 운행·정비 알림</summary>

<br>

차량 운행·주행거리·소모품 상태는 Telegram에서 확인합니다. [기존 차량관리 알림 예시](docs/images/car-care-telegram-status.png)

</details>

<details>
<summary>포트폴리오 · 공개 진입 화면</summary>

<br>

공개 주소에서는 현재 준비 안내가 표시됩니다. 프로젝트 운영 사례는 [포트폴리오 문서](docs/portfolio-devops.md)에 정리했습니다.

![포트폴리오 공개 페이지의 준비 안내](docs/images/current/portfolio.png)

</details>

<a name="검증"></a>

## ✅ 검증

2026-12-03 N100에서 Portal·뉴스·책·유튜브·거래 결과지와 거래 수집 감시기가 K3s에서 기동한 상태를 확인했습니다. Caddy·차량관리·System Agent·HomeOps 실행기는 Docker에서 실행 중입니다.

- 기존 02:30 연속 백업과 차량 후속 백업이 성공하면 거래 원장과 HomeOps 실행기 원장이 차례로 이어집니다. 2026-12-04 연속 백업 완료와 당일 거래 원장 정기 Job 성공을 확인했습니다. 같은 날 복기 호환 이미지로 별도 Drive 백업과 격리 복원을 검증했습니다. [거래 원장 복구](docs/trade-results-recovery.md)
- 2026-12-04 N100에서 거래 복기와 파일함 미리보기를 검증했습니다. MT4 정기 재수집 후 복기가 보존됐고, Portal에서는 인증·이미지·텍스트·PDF 두 페이지 미리보기와 원본 다운로드를 확인했습니다. GitHub 공개 점검은 대상 5곳의 HTTP 200 응답을 확인했고, 뉴스 수집 경고는 별도 제목으로 표시됩니다. [공개 상태 알림](docs/public-uptime-monitor.md)
- Mac에서 실제 Drive 백업의 Portal·책·유튜브·뉴스·차량·거래 원장·HomeOps 실행기 데이터를 격리 복원했습니다. HomeOps 첫 사본은 운영 요청 기록 0건이었습니다.
- Mac에서 암호화 설정 사본을 복구하고 Caddy·Tunnel 규칙과 Windows 예약 작업 정의를 확인했습니다. 네트워크가 차단된 K3s에 운영 Secret 19개를 복원해 대조했습니다. 새 Windows·WSL 장비에서 전체 서비스를 기동하는 복구 훈련은 별도입니다.
- 과거 Hyper-V VM A/B·PostgreSQL 동기 복제와 전원 재기동 후 자동 복구 검증은 [VM 운영 기록](docs/n100-vm-operations.md)에 남겨뒀습니다.

<a name="빠른-상태-확인"></a>

## 🔎 빠른 상태 확인

```sh
curl --fail --silent --show-error https://len.pe.kr/health
```

이 명령은 Portal 공개 경로의 응답을 확인합니다. 백업 완료 여부와 수집 상태는 각 작업의 증적에서 확인합니다.

<a name="변경과-증적"></a>

## 📝 변경과 증적

기능 브랜치에서 검증하고 PR 검사가 통과하면 main에 병합합니다. 병합 검증 뒤에는 작업 브랜치를 정리합니다. CI 증적은 90일 보존하며 장기 보관이 필요한 자료는 별도 증적 저장소에 보관합니다. [작업 완료 절차](docs/codex-work-loop.md) · [증적 보관 기준](docs/agent-loop-evidence.md)

<a name="운영-문서"></a>

## 📚 운영 문서

- [N100 장애 시 재구축 런북](docs/20261203_N100_재구축_런북.md)
- [Cloudflare Tunnel·Caddy](docs/cloudflare-tunnel.md)
- [N100 자동배포 정책](docs/n100-github-auto-deploy.md)
- [거래 원장 복원 절차](docs/trade-results-recovery.md) · [HomeOps 실행기 원장 백업 절차](docs/20261203_HomeOps_독립백업_준비.md)
- [운영 문서 색인](docs/README.md) · [변경·검증 절차](docs/codex-work-loop.md)
