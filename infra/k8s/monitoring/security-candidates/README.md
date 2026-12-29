# 모니터링·K3s 보안 수정 및 운영 재스캔

이 디렉터리의 Dockerfile은 격리 빌드에 사용함. 일부 검증 이미지는 별도 검토 후 N100 운영에 적용함. 아래에 이미지별 검증 및 실제 적용 결과를 기록함.

## 2026-12-26 패치 후보와 적용 경계

Linux AMD64 후보는 Go 1.27.5와 x/net v0.64.0으로 빌드했다. Caddy와 Prometheus 계열에서 필요한 compress 버전은 v1.20.2로 올렸다. Alpine 이미지는 해당 패키지를 사용할 때 BusyBox 1.37.0-r35, Kerberos 1.22.5-r0, SQLite 3.54.1-r1 이상을 요구한다. 아래 이전 검사 표는 당시 기록이다.

- [공통 설정](../release.n100.yaml)과 [node-exporter](../node-exporter.n100.yaml)는 로컬 이미지 참조를 사용한다. operator와 reloader는 같은 Dockerfile에서 각각 --target operator, --target reloader로 만든다. 새 빌드의 digest는 달라질 수 있다. 검사한 아카이브와 대상 플랫폼, 매니페스트, 설정 digest를 대조하고 일치하지 않으면 적용하지 않는다.
- 2026-12-26 01:21 UTC 기준 DB와 Trivy 0.76.1로 노트북에서 최종 OCI 아카이브 16개를 개별 검사했다. HIGH·CRITICAL은 모두 0건이었다. 대상은 Compose 5개, 수집기·거래 모니터·관측 검증기·릴레이, 노드 수집기와 공통 설정의 변경 이미지 6개다. Grafana 본체와 패키지 평가가 불가능했던 BusyBox 초기화 이미지, 미실행 CronJob은 이 결과에 포함하지 않는다.
- [자원 및 복구 절차](../../../../docs/n100-resources.md)와 [압박 경보](../../../../docs/pressure-alerts.md)를 따른다. node-exporter에서 CPU·메모리·PSI를 수집한 뒤 두 대기 시계열을 확인하고 경보를 적용한다. 검사 결과는 배포 증명이 아니다. N100의 [주간 검사와 대형 이미지 보류 기준](../../../../docs/ops-housekeeping.md)을 확인한다.

## N100 운영 적용과 재스캔

| 기준 | 반영 결과 | Trivy 원본 결과 |
|---|---|---|
| 2026-12-10 · [PR #757](https://github.com/Len-Yoon/personal-server/pull/757) | SQLite 대상 실행 역할 11개 교체. 거래 수집 감시기는 먼저 검증한 거래 앱 이미지와 다이제스트를 공유함. Grafana 사이드카 2개는 차트 94.5.0의 Helm 리비전 13으로 반영했으며 복구용 9~12를 보존함. | SQLite High 33 → 0건. 실행 이미지 27개와 PVC 보조 이미지 1개에서 전체 High 4건, Critical 0건. |
| 2026-12-10 · [PR #758](https://github.com/Len-Yoon/personal-server/pull/758) | Alloy의 `libc6`·`libc-bin`을 `2.39-0ubuntu8.13`으로 갱신함. Loki 로그 및 HTTP 시험에 쓰던 BusyBox 샘플 2개를 동일한 보완 이미지로 교체함. 새 Loki 로그와 HTTP 응답을 검증함. | 같은 범위에서 전체 High 2건, Critical 0건. 두 High는 아래 Grafana Tempo 판정에 해당함. SQLite High·Critical 0건. |

샘플은 배포 사양의 AMD64 매니페스트와 컨테이너 런타임이 표시하는 OCI 인덱스를 각각 해시로 확인함. 인덱스가 해당 매니페스트와 이미지 구성을 가리키는 것을 대조한 뒤 동일 이미지로 판정함. [반입 및 다이제스트 등록](../../README.md#loki-로그-관측-실습)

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
| `alloy` | v1.22.0의 기존 OTel HTTP 설정 API를 유지함. [공식 OTel 보안 수정](https://github.com/open-telemetry/opentelemetry-collector/commit/2583302d78e19c4cf7fda45b664ea55cdf39a735)의 제품 코드 세 파일을 백포트함. `libc6`과 `libc-bin`의 최소 버전은 `2.39-0ubuntu8.13`임. [Ubuntu 보안 공지](https://ubuntu.com/security/notices/USN-9730-1) | AMD64에서 glibc 패키지 버전, 기존 OTel 보완 바이너리 보존, 기존 Alloy 설정 및 샘플 로그 수집을 확인함 |
| `kube-state-metrics` | 공식 v2.20.0 소스에서 Go 및 HTTP/2·gRPC 의존성을 갱신함 | AMD64 후보 High·Critical 0. ARM64 격리 K3s에서 Node·Pod·Deployment 상태 변경 수집, 메트릭 이름 90개, health·telemetry 확인 |
| `grafana` | 공식 13.2.9 백엔드와 서명된 번들을 사용한다. Alpine 패키지와 Loki 플러그인은 별도 갱신한다. | 본체와 각 데이터소스 바이너리를 분리해 검사한다. 서명된 플러그인에 포함된 Go 모듈은 카탈로그의 패치 버전을 확인한다. |
| `grafana-chown` | Alpine 서명과 체크섬을 검증한 정적 BusyBox 패키지에서 chown 경로와 패키지 정보를 복사한다. | 로그인 셸이나 glibc 없이 초기화할 때만 `chown -R 472:472 /var/lib/grafana`를 실행한다. |
| Local Path Provisioner | 공식 [v0.0.38](https://github.com/rancher/local-path-provisioner/releases/tag/v0.0.38) AMD64 manifest `sha256:0f06f43fe58c1aa24fc9d62efd8f6fffe62afa6204f026e5882313991bcb4af7` 사용 | AMD64 후보 High·Critical 0. ARM64 격리 K3s에서 기존 PVC·PV 귀속과 데이터, 새 PVC, K3s 재기동 및 원복 확인 |
| `local-path-helper` | 기존 셸 기반 PVC 생성·정리 스크립트용 Alpine 사용자 공간 패키지를 갱신함 | AMD64 후보 High·Critical 0. ARM64 격리 K3s에서 전용 헬퍼의 새 PVC 생성·읽기·쓰기·삭제와 기존 PVC 데이터·ID 보존 확인 |

헬퍼 이미지는 기본 UID/GID를 `65534:65534`로 지정함. 격리 검증에서는 호스트 경로를 만들고 권한을 설정하는 Local Path Provisioner 전용 헬퍼의 컨테이너 템플릿에만 `runAsUser: 0`과 `runAsGroup: 0`을 지정함. 생산 반영 전에는 기존 헬퍼 설정과 이 실행 범위를 함께 검토함.

### Grafana 교체와 복구

[릴리스 설정](../release.n100.yaml)의 본체와 초기화 이미지에 Linux AMD64 manifest digest를 각각 고정한다. 로컬에서 전체 이미지를 검사하고, 빈 볼륨에서 파일 소유권 변경·기동·서명 검증과 이전 버전 SQLite 사본의 업그레이드를 확인한다. 이전 버전의 보안 예외를 새 번들에 자동 적용하지 않는다. 운영 대시보드의 데이터소스와 플러그인 버전을 비교하고, 서명 검사 우회나 미서명 플러그인 허용은 사용하지 않는다.

데이터소스는 Prometheus와 Loki, 내장 Alertmanager를 유지한다. Elasticsearch도 번들에 남겨 둔다. [Grafana 이미지](grafana/Dockerfile)의 `GF_PLUGINS_DISABLE_PLUGINS`는 사용하지 않는 데이터소스 10개의 번들 제거와 시작 시 자동 설치 차단에 함께 사용한다. Helm 환경 변수로 이 값을 덮어쓰지 않는다. 기존 PVC의 동일 ID 디렉터리는 로드 경로 밖에 보관하고 대시보드·알림·라이브러리 패널과 데이터소스 참조를 확인한 뒤 정리한다.

데이터소스를 추가할 때는 해당 ID를 제외 목록과 계약 테스트에서 함께 제거하고 서명된 번들을 확인한 뒤 새 이미지 digest로 배포한다. 복구 시에는 원래 위치가 비어 있는지 확인한 후 보관한 디렉터리와 이전 이미지 참조를 복원한다. 플러그인 구성만 바뀌는 경우 초기화 이미지와 버전 라벨은 유지한다.

두 이미지와 이전 참조를 미리 확보한다. SQLite를 일관되게 백업한 후 단일 복제본과 Recreate를 유지하며 두 이미지 참조와 Grafana 버전 라벨만 함께 교체한다. 운영 PVC를 두 프로세스에 동시에 연결하지 않는다. 실패하면 이전 참조를 함께 복원한다. DB 호환성 문제가 있으면 쓰기를 중지하고 보존한 DB를 검증한 후 복구한다. 내부 `/api/health`의 버전·DB 상태, 대시보드와 데이터소스, 기존 관측·알림을 다시 확인한다.

Alloy에서 사용한 두 로컬 교체 모듈은 Trivy가 업스트림 배포 버전과 동일한 방식으로 식별하기 어려울 수 있음. 두 건의 제거 근거는 스캔 수치와 함께 체크섬으로 고정된 수정, 링크된 모듈 정보, 스캔한 아카이브와 동일한 실행 바이너리를 대조한 결과임.

Alloy의 OS 보안 패키지만 갱신할 때는 위 빌드 명령에 `--build-context alloy-runtime=oci-layout:///절대경로@sha256:<검증한-AMD64-다이제스트>`를 추가해 기존 Alloy 바이너리를 유지할 수 있음. OCI 레이아웃은 기존 운영 다이제스트와 각 레이어의 체크섬을 대조한 아카이브에서 준비함.

네트워크 없이 빌드할 때는 Ubuntu의 `InRelease`, `Packages.xz`, Alloy Dockerfile의 OS 패키지 단계에 나열된 보안 패키지 13개를 Ubuntu 미러와 같은 경로에 두고 `--build-context alloy-security-mirror=<미러경로> --build-arg ALLOY_SECURITY_APT_URL=file:/mnt/ubuntu-security --network none`을 전달함. APT는 로컬 미러를 사용할 때도 Ubuntu 서명과 패키지 해시를 검증함.

K3s `v1.36.7+k3s1`의 공식 `mirrored-pause:3.10.2` AMD64 이미지에는 정적 `/pause` 실행 파일이 있음. OS 패키지 목록이 없으므로 스캐너 결과만으로 링크된 C 런타임의 취약점 상태를 판정할 수 없음. [K3s 공식 이미지 목록](https://raw.githubusercontent.com/k3s-io/k3s/v1.36.7%2Bk3s1/scripts/airgap/image-list.txt)

## 2026-12-10 Medium 보완

동일한 Trivy DB(2026-12-10 18:47 KST)에서 기존 운영 이미지와 후보를 AMD64 기준으로 비교함. 아래 건수는 이미지별 패키지 탐지 행임.

| 대상 | 변경 및 Mac 격리 검증 | Medium |
|---|---|---:|
| Alloy | 운영 Alloy 바이너리를 보존하고 Ubuntu util-linux·OpenSSL·zstd·tar 패키지를 갱신함. 비루트로 기존 설정 검사와 시험 로그 전송 확인. [Ubuntu 보안 공지](https://ubuntu.com/security/CVE-2026-76642) | 58 → 40 |
| Loki | v3.7.11을 Go 1.26.12로 재빌드함. 실제 배포 설정과 시험 PVC로 로그 수신·조회 확인. [Go 보안 권고](https://pkg.go.dev/vuln/GO-2026-6859) | 1 → 0 |
| Prometheus Operator·config-reloader | v0.95.2에서 Go 1.26.12와 OTel 보안 수정을 적용함. 차트 94.5.0 CRD로 Prometheus 생성과 리로더 기동 확인. [OTel 보안 권고](https://github.com/open-telemetry/opentelemetry-go/security/advisories/GHSA-q7gw-24fr-5p69) | 5 → 0 |
| Grafana 플러그인 | 기존 Grafana 런타임에 Catalog의 서명된 PostgreSQL 플러그인 14.1.0을 적용함. 시험 DB 접속, Prometheus·Loki 쿼리, 저장 대시보드 및 원복 확인. 나머지 12개 플러그인의 Go 탐지는 수정된 공식 서명 배포본 확인이 필요함. | 16 → 15 |

Alloy의 내장 Loki Ruler API 탐지는 남아 있으며 현재 설정은 Kubernetes 로그 수집과 Loki 전송만 사용함. Grafana 후보는 기존 레이어를 유지하며 위 Tempo 판정에 해당하는 플러그인도 동일함. [Alloy 내장 Loki 관련 권고](https://grafana.com/security/security-advisories/cve-2026-21726/)

- Grafana의 PostgreSQL 플러그인만 갱신할 때는 `--build-context grafana-runtime=oci-layout://<검증된-운영-OCI-레이아웃>@sha256:<검증한-AMD64-다이제스트>`를 추가함.
- Alloy·Loki 운영 이미지 원복은 보존된 직전 다이제스트를 해당 Deployment의 이미지 필드에 되돌린 뒤 로그가 들어오는지 확인함. 실습 리소스를 삭제하는 `observability-lab.sh --rollback`은 이미지 원복에 사용하지 않음.
- Operator Dockerfile은 `--target operator`와 `--target reloader`로 같은 소스에서 두 이미지를 빌드함. 동일한 Helm 차트에 두 이미지를 함께 설정하고 CRD와 알림 규칙을 보존함.

## 2026-12-10 잔여 Medium·Low 보완

기존 운영 범위인 실행 이미지 27개와 PVC 보조 이미지 1개의 동일 Trivy DB 결과를 대조함. 중복 패키지 탐지를 포함한 이미지별 행 기준으로 Medium 114건과 Low 30건을 검토함.

| 대상 | 조치와 Mac 격리 확인 | Medium·Low 후보 결과 |
|---|---|---|
| Python 실행 이미지 10개 | 빌드 과정의 pip를 26.3.1로 고정하고 최종 실행 이미지에서 pip와 ensurepip를 제거함. 기존에 setuptools가 있는 이미지에는 84.2.1을 적용함. 기존 앱 코드·런타임 구성·UID, HTTP/메트릭, 시험용 SQLite 읽기·쓰기 확인. [pip 안내](https://pypi.org/project/pip/26.3.1/) | 50·19 → 0·0 |
| Caddy·CoreDNS·metrics-server·kube-state-metrics | OpenTelemetry 보안 패키지를 갱신함. metrics-server와 kube-state-metrics의 CEL도 같은 호환 버전으로 갱신함. 프록시·DNS 조회·실제 노드 및 Pod 메트릭·`kubectl top`을 각각 확인함. [OpenTelemetry 권고](https://github.com/open-telemetry/opentelemetry-go/security/advisories/GHSA-q7gw-24fr-5p69) · [CEL 권고](https://pkg.go.dev/vuln/GO-2026-6094) | 8·6 → 0·0 |
| Grafana·Docker 소켓 프록시 | Alpine `zlib`을 `1.4-r0`으로 갱신함. 기존 저장 대시보드와 서명된 소스 조회, 합성 Docker API 허용·거부 계약 확인. [Alpine 보안 데이터](https://osv.dev/vulnerability/ALPINE-CVE-2026-4738) | zlib 2·0 → 0·0 |
| Alloy | Ubuntu Noble 공식 수정 상태와 비루트 실행을 대조함. 패키지 44행에 공식 수정 버전이 없으며, Ruler API 탐지는 링크된 Loki 커밋이 공식 수정 커밋을 이미 포함함을 확인함. 활성 Alloy는 Kubernetes 로그를 Loki에 전송함. [Ubuntu 보안 추적](https://ubuntu.com/security/cves) · [Loki 수정 PR](https://github.com/grafana/loki/pull/20437) | 원본 탐지 40·5 |
| Grafana의 남은 번들 플러그인 | 조회한 공식 서명 배포본의 Go 표준 라이브러리와 InfluxDB OpenTelemetry를 대조함. Grafana 재기동 검증은 기존 플러그인 볼륨을 모사해 수행함. [Go 보안 권고](https://pkg.go.dev/vuln/GO-2026-6859) | 원본 탐지 14·0 |

## 운영 적용 전에 확인할 사항

- 같은 환경에서 생산 이미지와 후보, 직전 복구 이미지의 다이제스트를 재검사함. 보안 도구 체인의 새 릴리스가 발표되면 빌드 핀과 스캔 DB를 함께 대조함.
- Local Path Provisioner의 `local-storage.yaml.skip`은 packaged manifest 전체의 재적용을 건너뜀. K3s 버전 변경 때 Deployment뿐 아니라 RBAC·ConfigMap·StorageClass의 업스트림 차이도 대조함.
- 모니터링 교체 전에는 실제 Helm 값으로 렌더해 변경할 이미지와 나머지 리소스를 비교함. PVC·대시보드·수집 대상·규칙·알림 경로를 기준선과 확인하며, N100 적용과 복귀 검증은 별도 운영 작업으로 기록함.
