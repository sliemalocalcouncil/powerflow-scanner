# PowerFlow 7.1 · 미국장 마감 스캐너

개인용 무료 Yahoo Finance 데이터를 yfinance로 조회합니다. 시세 API 키는 필요 없습니다. 미국 주식 정규장 마감 후 실행하며 실시간 매매용이 아닙니다. 무료 서비스의 지연과 호출 제한, 결측 가능성이 있습니다. 원래 점수와 진입 필터를 유지했습니다.

## GitHub 설치

1. 비공개 저장소의 기본 브랜치 루트에 압축을 푼 내용물을 넣으세요. 숨김 폴더인 .github/workflows/ 안의 main.yml도 반드시 포함하세요. 기존 같은 이름의 파일은 교체하고 별도 구버전 발송 워크플로는 비활성화하세요. 기존 results/와 state.json을 지우지 마세요. v6_archive는 과거 원본이며 새 성과와 합산하지 않습니다.
2. Settings → Secrets and variables → Actions → New repository secret에 아래 값을 등록하세요. 기존 값이 있으면 재사용합니다.

| 이름 | 입력 |
|---|---|
| GMAIL_USER | 발송 Gmail 주소 |
| GMAIL_APP_PASSWORD | Google 2단계 인증 후 발급한 앱 비밀번호 |
| MAIL_TO | 선택. 수신 주소를 쉼표로 구분. 생략하면 본인에게 발송 |

[Google 앱 비밀번호 발급](https://myaccount.google.com/apppasswords) · [도움말](https://support.google.com/mail/answer/185833?hl=ko)

3. Actions 실행이 활성화되고 github-actions[bot]이 기본 브랜치에 결과를 커밋할 수 있어야 합니다. 조직 정책이나 브랜치 보호가 직접 쓰기를 막으면 저장이 실패합니다. 이 경우 실행의 Artifacts에서 결과와 state.json을 복구한 뒤 중복 발송에 주의하세요.
4. Actions → PowerFlow 7.1 Daily Close → Run workflow에서 기본 브랜치를 선택하세요.

| 모드 | 동작 |
|---|---|
| preview | 처음 테스트할 때 선택. 이메일과 운영 기록 변경 없이 Artifacts의 preview/email_preview.html 확인 |
| send | 가장 최근 마감 세션을 저장하고 발송. 이미 발송한 세션은 생략 |
| resend | 이미 보낸 세션도 다시 계산하고 메일 재발송. 해당 날짜의 기록 교체 |

한국시간 화~토 07시 17분과 08시 47분에 자동 실행을 예약합니다. GitHub 대기열에 따라 지연될 수 있습니다. 미국 휴장 시 가장 최근 발송 세션과 같으면 건너뜁니다. 최초 실행 때는 직전 마감일을 처리합니다. 스캔이 성공했지만 메일만 실패하면 Actions는 성공으로 종료하고 노란 경고와 요약에 메일 상태를 표시합니다. 실제 데이터 수집 기준 미달, 테스트 실패, 결과 저장 실패는 계속 Actions 실패로 처리합니다.

### 이메일 장애 복구

- `results/mail_status.json`에서 세션 날짜, 상태, 진단, 시도 횟수를 확인합니다. `missing_configuration`이면 해당 GitHub Actions Secret을 등록하세요. `authentication_failed`이면 Google 앱 비밀번호를 갱신하세요. `MAIL_TO` 생략 시 GMAIL_USER로 발송합니다.
- 465 SSL 연결 실패 또는 명시적인 임시 SMTP 거부는 최대 3회 시도하며 587 STARTTLS도 사용합니다. 인증 실패는 무의미하게 재시도하지 않습니다.
- 메일 실패해도 CSV 및 성과 데이터는 저장되고, Actions Artifacts의 `preview/email_preview.html` 및 `preview/email_preview.txt`에서 동일한 리포트를 확인할 수 있습니다. 리포트 본문은 Git에 추가하지 않습니다.
- SMTP 서버가 메시지를 수락하고 모든 수신자가 수락된 경우만 `state.json` 발송 완료로 표시합니다. 실제 받은편지함 도착까지 보증하는 것은 아닙니다. 동일 세션은 정상 발송 시 자동 중복 방지합니다.
- 미설정·인증 실패 등을 해결한 후 같은 세션에 `send`로 수동 재실행하면 다시 발송합니다. 일부 수신자만 수락하거나 DATA 중 연결이 끊겨 발송 여부가 불명확하면 같은 세션의 자동 재발송을 차단합니다. 받은편지함 확인 후 필요할 때만 `resend`를 사용하세요. 이후 세션의 메일은 정상 시도합니다. 과거 미발송 세션의 자동 일괄 소급 발송은 하지 않습니다.
- 메일 성공 후 Git 저장에 실패하면 백업에서 중복 메일이 갈 수 있으므로 Artifacts의 state.json을 확인하세요.

## 계산과 저장

- NYSE 일정상 폐장 30분이 지난 최근 세션을 사용합니다. 정규장 15분봉 26개를 30분봉 13개로 결합합니다. 13시 조기 폐장일은 14개를 7개로 결합합니다. 장전 고점은 장전 데이터가 있을 때만 계산합니다.
- QQQ, SPY, 섹터 ETF와 종목 모두 첫 정규장 시가에서 출발합니다. 마감 판정과 성과의 기준가는 Yahoo 일봉 Close입니다. 공급자의 사후 정정 가능성이 있습니다.
- 당일 정규장 봉 또는 최근 일봉이 부족한 종목은 제외합니다. QQQ·SPY 분봉 누락 또는 전체 유효 비율 70% 미만 시 잘못된 빈 리포트를 방지하기 위해 중단합니다. 70%는 운영상 설정값입니다. 일부 누락은 메일에 표시합니다.
- results/scan_날짜.csv는 유지 우선, 점수순 상위 30개입니다. results/excluded.csv에 최신 제외 사유가 기록됩니다.
- results/signal_history.csv에 리포트 종목별 1·5·10·20·40·50거래일 가격 수익률(%)을 누적합니다. 거래일은 거래소 달력으로 지정합니다. 해당 일봉이 없거나 만기가 오기 전이면 빈칸으로 둡니다. 조회 가능한 기간 내 동일한 분할 기준의 종가로 재계산합니다. 배당, 수수료, 환율, 체결 비용은 제외합니다. 마감 후 메일을 받으므로 이 수치는 실제 체결 수익률과 다릅니다.
- results/performance_summary.csv와 메일은 1일 수익률이 있는 최근 40개 신호일의 1일·5일 통계입니다. 장기 수익률은 누적 CSV에서 확인하세요. 추가로 latest_scan.txt, run_meta.json 및 루트 state.json이 생성됩니다.
- Git 저장 외에 Actions 실행 결과를 최대 30일간 Artifacts에 보관하도록 설정했습니다. 비공개 저장소 사용을 권장합니다.

## 로컬 점검

Python 3.12에서 프로젝트 루트로 이동해 실행하세요.

```bash
python -m pip install -r requirements.txt
python -m unittest -v
DRY_RUN=true python powerflow_scanner_v7.py
```

Windows PowerShell에서는 마지막 명령 전에 별도 줄에 `$env:DRY_RUN = "true"`를 입력하고 `python powerflow_scanner_v7.py`를 실행하세요. 실제 앱 비밀번호를 파일에 넣거나 커밋하지 마세요.

[조회 라이브러리](https://ranaroussi.github.io/yfinance/reference/api/yfinance.download.html) · [거래소 달력](https://pandas-market-calendars.readthedocs.io/)
