# 모니터링·K3s 보안 수정 후보

운영 이미지의 High 탐지에 대응해 원본 버전과 실행 계약을 유지하는 후보를 검증함. 이 디렉터리는 격리 빌드에 사용함. 운영 Helm 값, K3s AddOn, 예약 작업 및 실습 Deployment에는 후보를 연결하지 않음.

## 빌드와 판정

Mac에서 Linux AMD64 OCI 아카이브를 생성함. `<대상>`은 아래 표의 디렉터리명이고, `<OCI 빌더>`는 `docker buildx ls`에서 확인한 OCI 출력 지원 빌더임.

```sh
target=kube-state-metrics
builder=personal-server-oci
context="infra/k8s/monitoring/security-candidates/$target"
docker buildx build --builder "$builder" \
  --platform linux/amd64 --provenance=false --sbom=false \
  --output type=oci,dest=./candidate-amd64.oci.tar \
  -f "$context/Dockerfile" "$context"
```

아카이브 SHA-256, OCI manifest 및 config 다이제스트와 스캐너 DB 기준 시각을 기록함. 운영·후보 이미지는 동일한 DB에서 검사하고 High·Critical 결과, 패키지 식별 여부, 실제 버전 및 기존 기능을 비교함. 이미지 빌드가 성공해도 기능 검증이 남아 있으면 후보로만 유지함.

| 대상 | 보완 범위 | Mac 격리 검증 |
|---|---|---|
| `coredns` | 공식 v1.15.0 소스에서 `x/net`을 v0.62.0으로 갱신함. 기존 본체 탐지 11건은 v1.15.0 소스가 수정 릴리스 v1.14.7을 포함함을 대조함 | AMD64 후보 High·Critical 0. 비루트 DNS 53번 응답과 메트릭 확인. [소스 비교](https://github.com/coredns/coredns/compare/v1.14.7...v1.15.0) |
| `prometheus` | 공식 v3.16.0 소스에서 Prometheus·promtool의 `x/net`을 v0.62.0으로 갱신함 | AMD64 후보 High·Critical 0. 웹 UI·합성 메트릭 수집·규칙 평가·promtool 확인 |
| `alertmanager` | 공식 v0.35.1 소스에서 Alertmanager·amtool의 `x/net`을 v0.62.0으로 갱신함 | AMD64 후보 High·Critical 0. 웹 UI·amtool 설정 검사·내부 시험 수신기로 전달 확인 |
| `alloy` | v1.22.0의 기존 OTel HTTP 설정 API를 유지함. [공식 보안 수정](https://github.com/open-telemetry/opentelemetry-collector/commit/2583302d78e19c4cf7fda45b664ea55cdf39a735)의 제품 코드 세 파일을 백포트함 | AMD64 후보 High·Critical 0. 양쪽 로컬 모듈 교체가 빌드 정보에 포함됨을 확인하고 기존 HTTP 설정·압축 테스트와 Loki 로그 전송 통과 |
| `kube-state-metrics` | 공식 v2.20.0 소스에서 Go 및 HTTP/2·gRPC 의존성을 갱신함 | AMD64 후보 High·Critical 0. ARM64 격리 K3s에서 Node·Pod·Deployment 상태 변경 수집, 메트릭 이름 90개, health·telemetry 확인 |
| `grafana` | v13.2.7 소스의 OpenFGA를 v1.23.0으로 올려 백엔드를 재빌드함. BusyBox·OpenSSL 및 7개 데이터소스 플러그인을 갱신하며 Grafana Catalog 서명을 유지함 | AMD64 High 탐지 22 → 2, Critical 0. OpenFGA 관련 테스트 및 활성 상태의 같은 시험 SQLite 기동·원복, 플러그인 서명과 대시보드·데이터소스 확인. [OpenFGA 공식 보안 권고](https://github.com/advisories/GHSA-637h-v79h-mvqf) |
| Local Path Provisioner | 공식 [v0.0.38](https://github.com/rancher/local-path-provisioner/releases/tag/v0.0.38) AMD64 manifest `sha256:0f06f43fe58c1aa24fc9d62efd8f6fffe62afa6204f026e5882313991bcb4af7` 사용 | AMD64 후보 High·Critical 0. ARM64 격리 K3s에서 기존 PVC·PV 귀속과 데이터, 새 PVC, K3s 재기동 및 원복 확인 |
| `local-path-helper` | 기존 셸 기반 PVC 생성·정리 스크립트용 Alpine 사용자 공간 패키지를 갱신함 | AMD64 후보 High·Critical 0. ARM64 격리 K3s에서 전용 헬퍼의 새 PVC 생성·읽기·쓰기·삭제와 기존 PVC 데이터·ID 보존 확인 |

헬퍼 이미지는 기본 UID/GID를 `65534:65534`로 지정함. 격리 검증에서는 호스트 경로를 만들고 권한을 설정하는 Local Path Provisioner 전용 헬퍼의 컨테이너 템플릿에만 `runAsUser: 0`과 `runAsGroup: 0`을 지정함. 생산 반영 전에는 기존 헬퍼 설정과 이 실행 범위를 함께 검토함.

Helm 차트 94.5.0에서 Grafana, kube-state-metrics, Prometheus와 Alertmanager 후보를 렌더함. 생성 리소스 112개에서 네 대상의 이미지 참조와 Prometheus Operator CR의 대응 이미지 해시만 바뀜을 대조함. 이 결과는 Mac 렌더링 증거이며 운영 릴리스의 실제 값과 적용 결과는 별도 확인 사항임.

Grafana 후보의 Trivy 원본 High 탐지 2건은 모두 내장 Tempo의 Go 의사 버전에 해당함. 실제 내장 참조 `bcfe9f230c1d`가 두 수정 커밋 `650eb1985a0` 및 `bb8ca663`을 포함함을 대조함. OpenFGA 탐지는 공식 수정 버전 v1.23.0에서 해소됨. [Tempo 공식 보안 권고](https://github.com/advisories/GHSA-p4r4-xvrq-gvmc) · [Tempo S3 수정](https://github.com/grafana/tempo/pull/6711)

Grafana의 Logger 호환 코드는 OpenFGA 진단 계산을 허용하고 기존 Grafana 로그 출력 필터를 유지함. 운영 트래픽의 진단 비용과 실제 권한 정책·데이터소스의 회귀 여부는 운영 적용 전에 대조할 항목임.

Alloy에서 사용한 두 로컬 교체 모듈은 Trivy가 업스트림 배포 버전과 동일한 방식으로 식별하기 어려울 수 있음. 두 건의 제거 근거는 스캔 수치와 함께 체크섬으로 고정된 수정, 링크된 모듈 정보, 스캔한 아카이브와 동일한 실행 바이너리를 대조한 결과임.

## 운영 적용 전에 확인할 사항

- 같은 환경에서 생산 이미지와 후보, 직전 복구 이미지의 다이제스트를 재검사함. 보안 도구 체인의 새 릴리스가 발표되면 빌드 핀과 스캔 DB를 함께 대조함.
- Local Path Provisioner의 `local-storage.yaml.skip`은 packaged manifest 전체의 재적용을 건너뜀. K3s 버전 변경 때 Deployment뿐 아니라 RBAC·ConfigMap·StorageClass의 업스트림 차이도 대조함.
- 모니터링 교체 전에는 실제 Helm 값으로 렌더해 변경할 이미지와 나머지 리소스를 비교함. PVC·대시보드·수집 대상·규칙·알림 경로를 기준선과 확인하며, N100 적용과 복귀 검증은 별도 운영 작업으로 기록함.
