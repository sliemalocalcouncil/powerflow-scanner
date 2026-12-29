# PowerFlow 7.1 · 미국장 마감 스캐너

개인용 무료 Yahoo Finance 데이터를 yfinance로 조회합니다. 시세 API 키는 필요 없습니다. 미국 주식 정규장 마감 후 실행하며 실시간 매매용이 아닙니다. 무료 서비스의 지연과 호출 제한, 결측 가능성이 있습니다. 원래 점수와 진입 필터를 유지했습니다.

## GitHub 설치

1. 저장소 기본 브랜치 루트에 스캐너 및 `.github/workflows/main.yml`을 설치합니다. 기존 `results/` 및 `state.json`은 보존합니다. 추가적인 인증 Secret이나 개인 API 키는 필요하지 않습니다.
2. Actions 실행이 활성화되고 github-actions[bot]이 기본 브랜치에 결과를 커밋할 수 있어야 합니다. 조직 정책이나 브랜치 보호로 저장이 실패하면 실행의 Artifacts에서 결과를 확인할 수 있습니다.
3. Actions → PowerFlow 7.1 Daily Close → Run workflow에서 기본 브랜치를 선택합니다.

| 모드 | 동작 |
|---|---|
| preview | 운영 데이터 변경 없이 미리보기 및 Artifacts 생성 |
| scan | 최근 확정 마감 세션을 분석 및 저장. 이미 정상 저장한 세션은 생략 |
| rescan | 같은 세션을 강제 재계산해 해당 날짜 기록 교체 |

한국시간 화~토 07시 17분과 08시 47분에 자동 실행합니다. GitHub 대기열에 따라 지연될 수 있습니다. 미국 휴장 및 같은 마감 세션의 중복 운영 실행은 생략합니다. 최초 전환 시 기존 성과 데이터를 유지한 채 최근 세션을 한 번 재계산합니다. 실제 데이터 수집 기준 미달, 테스트 실패, 결과 저장 실패는 Actions 실패로 처리합니다.

HTML 및 텍스트 리포트는 Actions Artifacts의 `preview/report.html`과 `preview/report.txt`에서 다운로드합니다. 운영 CSV와 상태는 기존 위치에 저장됩니다. 기존 이메일 발송 기능과 관련 인증 설정은 제거되었습니다.

## 계산과 저장

- NYSE 일정상 폐장 30분이 지난 최근 세션을 사용합니다. 정규장 15분봉 26개를 30분봉 13개로 결합합니다. 13시 조기 폐장일은 14개를 7개로 결합합니다. 장전 고점은 장전 데이터가 있을 때만 계산합니다.
- QQQ, SPY, 섹터 ETF와 종목 모두 첫 정규장 시가에서 출발합니다. 마감 판정과 성과의 기준가는 Yahoo 일봉 Close입니다. 공급자의 사후 정정 가능성이 있습니다.
- 당일 정규장 봉 또는 최근 일봉이 부족한 종목은 제외합니다. QQQ·SPY 분봉 누락 또는 전체 유효 비율 70% 미만 시 잘못된 빈 리포트를 방지하기 위해 중단합니다. 70%는 운영상 설정값입니다. 일부 누락은 리포트에 표시합니다.
- results/scan_날짜.csv는 유지 우선, 점수순 상위 30개입니다. results/excluded.csv에 최신 제외 사유가 기록됩니다.
- results/signal_history.csv에 리포트 종목별 1·5·10·20·40·50거래일 가격 수익률(%)을 누적합니다. 거래일은 거래소 달력으로 지정합니다. 해당 일봉이 없거나 만기가 오기 전이면 빈칸으로 둡니다. 조회 가능한 기간 내 동일한 분할 기준의 종가로 재계산합니다. 배당, 수수료, 환율, 체결 비용은 제외합니다. 마감 후 계산하므로 이 수치는 실제 체결 수익률과 다릅니다.
- results/performance_summary.csv와 리포트는 1일 수익률이 있는 최근 40개 신호일의 1일·5일 통계입니다. 장기 수익률은 누적 CSV에서 확인하세요. 추가로 latest_scan.txt, run_meta.json 및 루트 state.json이 생성됩니다.
- Git 저장 외에 Actions 실행 결과를 최대 30일간 Artifacts에 보관하도록 설정했습니다. 비공개 저장소 사용을 권장합니다.

## 로컬 점검

Python 3.12에서 프로젝트 루트로 이동해 실행하세요.

```bash
python -m pip install -r requirements.txt
python -m unittest -v
DRY_RUN=true python powerflow_scanner_v7.py
```

Windows PowerShell에서는 마지막 명령 전에 별도 줄에 `$env:DRY_RUN = "true"`를 입력하고 `python powerflow_scanner_v7.py`를 실행하세요.

[조회 라이브러리](https://ranaroussi.github.io/yfinance/reference/api/yfinance.download.html) · [거래소 달력](https://pandas-market-calendars.readthedocs.io/)
