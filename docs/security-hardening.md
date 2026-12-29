# 정적 보안 검사와 Trivy 경고

## 검사 범위

- GitHub의 저장소 검사와 N100에서 사용하는 이미지 검사는 별개입니다. [주간 이미지 검사 활성 상태와 보류 기준](ops-housekeeping.md)을 확인합니다.
- 앱·백업·관측 이미지의 OS와 라이브러리를 검사합니다. 반입 파일의 체크섬과 실행 이미지의 다이제스트를 대조하고, 서비스 계정 권한으로 필요한 모듈을 불러올 수 있는지 확인합니다.
- 백업 작업은 템플릿에 지정한 이미지와 실제 정기 실행에서 사용한 이미지 ID를 대조합니다.

## 설정 검사

추적 파일만 담은 임시 디렉터리에서 Trivy 0.76.1의 내장 규칙으로 아래 명령을 실행한다. 규칙 업데이트에 따라 GitHub 결과가 달라질 수 있다. 원문 JSON은 외부에 게시하지 않고 검사 ID와 건수만 공유한다.

```sh
trivy config --skip-check-update --severity MEDIUM,HIGH,CRITICAL --format json . |
  jq -r '.Results[].Misconfigurations[]? | [.Severity, .ID] | @tsv' | sort | uniq -c
```

node-exporter는 Pod의 기본 seccomp 프로필로 RuntimeDefault를 사용합니다(KSV-0104). Grafana 후보 이미지는 작업 디렉터리를 바꾸지 않고 지정한 절대 경로 아래의 플러그인만 교체합니다(DS-0013).

### MEDIUM 경고 검토 기준

아래 항목은 일괄 무시하지 않는다. 리소스 변경 시 해당 통제가 유지되는지 검토한다.

| 규칙 | 대상과 남긴 이유 | 재검토 조건 |
|---|---|---|
| KSV-0125 | Portal 백업, node-exporter, Loki 실습, SLO, SRE 감사, relay. 이미지 digest를 고정했으나 출처 신뢰는 별도 검증이 필요하다. | 교체 전 빌드 출처와 digest를 대조하고 승인된 저장소로 이전을 검토한다. |
| KSV-0049 | 백업, SLO, 감사, relay. 상태·증적·복구 신호 기록에 이름을 제한한 ConfigMap 쓰기 권한이 필요하다. | 역할 변경 시 resourceNames와 실제 쓰기 동사를 대조하고 미사용 권한을 제거한다. |
| KSV-0022 | Book·Crawler·Portal·YouTube 백업 초기화에서 임시 작업 공간 소유권과 모드를 맞추려고 CHOWN, FOWNER를 추가한다. | 볼륨 변경 시 비루트 초기화와 백업·복원을 격리 검증한 뒤 권한을 줄인다. |
| KSV-0023 | 거래 업로더가 호스트의 CSV 한 파일을 읽기 전용으로 사용한다. 호스트 파일 접근 위험이 남는다. | 입력 전달 방식 변경 시 hostPath를 제거하고 수집 결과를 대조한다. |
| DS-0001 | HA 실습 Dockerfile의 치환 전 변수다. [렌더러](../infra/k8s/ha-lab/run.py)는 허용된 Python 태그와 SHA-256 digest 형식을 함께 검사한다. | 렌더러 변경 시 고정되지 않은 이미지 거부를 검증한다. |

## Python 정적 분석

[보안 워크플로](../.github/workflows/trivy-security.yml)는 PR, main push, 주간 및 수동 실행에서 기존 Trivy 파일·설정 HIGH·CRITICAL 차단과 별도로 Ruff를 실행한다. Linux x86-64 휠의 버전과 SHA-256을 함께 고정한다. 업그레이드할 때 두 값을 함께 확인한다.

```sh
ruff check --isolated --ignore-noqa --no-cache --select S2,S3,S5,S6,S7 --ignore S310,S603,S607,S608,S704 --exclude tests --statistics .
```

역직렬화, 동적 평가, TLS 검증 해제, 셸 호출 등 선택 규칙의 위반은 실패로 처리한다. CI는 코드 원문 대신 규칙별 건수만 출력한다. 로컬에서 위치 확인이 필요하면 `--statistics`를 `--output-format concise`로 바꾼다.

테스트 디렉터리와 S1 계열은 검사 범위 밖이다. URL 허용 범위(S310), 외부 명령 인자와 실행 경로(S603·S607), 동적 SQL(S608), HTML 안전 처리(S704)는 기존 호출의 입력 출처와 검증 경계를 별도로 검토해야 하므로 초기 차단 규칙에서 제외했다. 각 호출부 정리 후 해당 규칙을 다시 활성화한다.
