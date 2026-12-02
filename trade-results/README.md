# 자동매매 결과지

MT4 상세 계좌 보고서에서 청산된 매수·매도를 가져와 한국시간 청산일별 건수와 순손익을 표시합니다. 입출금과 미청산 거래는 제외합니다. 한 서비스 원장에는 한 계좌만 가져오며, 금액은 계좌 통화로 표시합니다.

## 실행

- Python 3.11에서 `requirements.txt`를 설치하고 이 디렉터리에서 `uvicorn app.main:app --host 127.0.0.1 --port 8004`를 실행합니다.
- `TRADE_RESULTS_PASSWORD`에 1~128자의 공백 없는 ASCII 비밀번호를 공급합니다. `TRADE_RESULTS_ACCOUNT`에는 해당 MT4 계좌 번호를 설정합니다. 보고서의 계좌 번호는 메모리에서만 대조됩니다. 웹 로그인은 `/auth/login`에서 비밀번호만 받습니다. HTTPS 전용 세션은 최대 8시간 유지되며 로그아웃이나 서비스 재시작 시 종료됩니다. `TRADE_RESULTS_ORIGIN`에는 브라우저가 접속하는 정확한 주소(HTTPS 예시 `https://trades.example.invalid`)를 설정합니다.
- 공개 로그인은 Cloudflare Tunnel을 통해서만 제공하며, Cloudflare가 설정한 방문자 IP를 기준으로 실패 횟수를 제한합니다. 클러스터 내부 주소와 포트는 외부에 직접 노출하지 않습니다.
- 컨테이너는 포트 8004를 사용합니다. 거래 원장은 `/data/trade-results/closed-trades.json`에 저장합니다. 운영에서는 거래 서비스 전용 저장소를 해당 디렉터리에 연결하고 HTTPS 뒤에서 제공합니다. Portal에는 승인된 HTTPS 거래 서비스 주소를 `TRADE_RESULTS_URL`로 설정합니다.

## 상세 보고서 가져오기

1. MT4 계좌 내역에서 대상 기간을 지정한 뒤 영문 **Save as Detailed Report**로 HTML을 저장합니다.
2. 결과지에 로그인하고 파일, 계좌 통화, 거래 당시 브로커 UTC 오프셋을 선택하여 가져옵니다.
3. 해당 날짜의 청산 건수와 순손익을 MT4 보고서와 대조합니다.

보고서는 1 MiB 및 10,000개 거래까지 받습니다. 지원하지 않는 표와 0이 아닌 세금이 있는 보고서는 거절합니다. 브로커가 서머타임을 사용하는 경우 오프셋이 같은 거래 기간으로 나눕니다. 오픈과 청산 사이에 오프셋이 바뀐 거래는 현재 형식으로 정확히 가져올 수 없습니다. 원본 HTML은 서버에 저장하지 않습니다.

## 읽기 전용 자동 수집

MT4에 설치한 `tools/mt4/ClosedTradesExport.mq4` 익스퍼트를 별도 차트에 연결하면 주기적으로 청산 거래 CSV를 내보냅니다. 동봉한 업로더를 Windows에서 주기 실행합니다. 서비스와 업로더는 같은 임의의 `MT4_IMPORT_TOKEN`을 사용하며, 수집 계좌와 거래 당시 브로커 오프셋을 서비스의 `TRADE_RESULTS_ACCOUNT`, `MT4_SERVER_OFFSET`에 각각 설정합니다. 이 경로는 한국시간 2026-12-01 이후에 청산한 거래만 집계합니다. 고정 오프셋을 적용할 수 있는 기간만 사용합니다.

### N100 조회 비밀번호 변경

N100의 `C:\personal-server\.env`에서 `TRADE_RESULTS_PASSWORD` 한 줄을 수정합니다. 영문, 숫자 및 `_ @ . -`를 사용할 수 있습니다. WSL에서 아래 명령을 실행하면 해당 값만 거래 결과지에 반영됩니다.

```bash
cd /mnt/c/personal-server
python3 infra/k8s/tools/trade-results-password-sync.py --go
```

현재 값과 같으면 재시작하지 않습니다. 값이 다르면 거래 결과지만 재시작하며, 이전 전용 Secret은 롤백을 위해 보관합니다.
