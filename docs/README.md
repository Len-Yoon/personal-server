# 프로젝트 문서

## 현재 운영 기준

[운영 구조와 화면 출처](images/README.md) · [Windows 노트북에서 개발하기](n100-remote-development.md) · [운영 상태 점검](operations-reference.md#운영-상태-확인-기록)

| 문서 | 내용 |
|---|---|
| [N100 자원 산정](n100-resources.md) · [압박 경보와 재시작 분석](pressure-alerts.md) | 모니터링 자원 기준과 Telegram 진단 |
| [운영 점검과 보존 정책](ops-housekeeping.md) | 로그 집계·차량 백업 Pod 정리와 비활성 상태인 N100 이미지 검사 일정 |
| [N100 재구축 런북](20261203_N100_재구축_런북.md) | 현재 Windows·WSL 운영의 설정, 암호화 보관, 서비스별 복원과 공개 전환 순서 |
| [Cloudflare Tunnel](cloudflare-tunnel.md) | WSL Tunnel·Caddy의 공개 진입 경로와 외부 접속 확인 |
| [N100 자동배포 정책](n100-github-auto-deploy.md) | GitHub 자동배포의 비활성 상태, 수동 운영 적용 기준과 자동배포용 허용 범위 |
| [거래 원장 복원](trade-results-recovery.md) · [HomeOps 원장 백업](20261203_HomeOps_독립백업_준비.md) | 02:30 연속 백업의 후속 작업, 원격 사본과 과거 Mac 격리 복원 기록 |
| [운영 참조](operations-reference.md) | 현재 백업·서비스 운영 경계와 이전 절차 조회 |
| [텔레그램 운영 보고](operations-reference.md#장애-알림과-복구) · [HetrixTools Portal 감시](public-uptime-monitor.md#hetrixtools-portal-감시) · [공개 상태 감시](public-uptime-monitor.md) | 장애·복구, 수집 지연, 백업 7종 누락 감지, 주간 보고와 월간 점검의 알림 경로 |
| [운영 로드맵](operations-roadmap.md) | 현재 Windows·WSL의 재기동·독립 복구·SLO 확인 기준 |
| [변경·검증 절차](codex-work-loop.md) | 로컬 검증, 공식 CI, 운영 반영 증거 관리 |
| [정적 보안 검사와 Trivy 경고](security-hardening.md) | CI 차단 기준, 남은 설정 경고와 재검토 조건 |
| [작업 증적 보관 기준](agent-loop-evidence.md) | CI와 운영 결과의 보존 기준 |

## 운영 고도화 후보 (격리 검증용, 운영 미적용)

| 문서 | 내용 |
|---|---|
| [7종 백업 격리 복원 검증](isolated-seven-backup-restore.md) | 암호화 사본 검증, 단계별 소요 시간, 독립 장비 정기 검증 준비 |
| [Book Memo 이미지 교체·원복](book-memo-image-release.md) | 단일 쓰기 서비스의 승인된 이미지 변경 실습 |
| [Portal Ready 릴리스 게이트](slo-release-gate.md) | 최신 7일 표본의 에러 버짓 판정과 배포 보류 기준 |

## 면접·포트폴리오

| 문서 | 내용 |
|---|---|
| [N100 운영 사례 및 면접 문답](portfolio-devops.md) | 현재 WSL·K3s 1분 소개와 운영 검증 문답, 이전 Hyper-V 복구 실습 사례 |
| [제출용 소개 문안](portfolio-content.md) | 프로젝트 구조, 어려웠던 점, 운영에서 확인한 결과와 한계 |
| [V1 직접 학습 계획](20261026_V1_고도화학습계획.md) | 운영 구조를 직접 설명하고 장애 확인 순서를 정리할 때 사용 |

## 구성 이력과 서비스별 운영 참조

Hyper-V VM A/B 검증 기록과 현재 WSL·K3s 운영에 필요한 구성요소별 절차임.

| 문서 | 내용 |
|---|---|
| [이전 VM 운영 기준](n100-vm-operations.md) | Hyper-V VM A/B와 PostgreSQL 동기 복제 검증 이력 |
| [Windows·WSL 운영](n100-mt4-setup.md) | 현재 단일 호스트의 웹 스택 자동 시작과 MT4 로그인 트리거 |
| [K3s·모니터링·백업](../infra/k8s/README.md) | Kubernetes 운영 도구와 복원 기록 |
| [Book Memo K3s 현재 운영 기준](operations-reference.md#book-memo-k3s-현재-운영-기준) | Book Memo의 현재 단일 쓰기와 원복 절차 |
| [뉴스 수집 K3s 현재 운영 기준](operations-reference.md#뉴스-수집-k3s-현재-운영-기준) | 뉴스 수집기의 현재 단일 쓰기와 원복 절차 |
| [복구 훈련 절차](recovery-drill.md) | 당시 Kubernetes 환경에서 실행한 격리 복구 훈련 |
