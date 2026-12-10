# 전세 점검용 시세 참고 MCP 서버 (Streamable HTTP, /mcp)
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# 루트가 아닌 사용자로 실행
RUN groupadd --system --gid 10001 app \
 && useradd --system --uid 10001 --gid app --home-dir /app --shell /usr/sbin/nologin app

WORKDIR /app

COPY requirements.txt .
RUN pip install -r requirements.txt

COPY server.py sigungu.py trades.py safe_text.py ./
COPY data ./data

USER app

# 빌더의 '컨테이너 포트' 기본값과 같은 8000 (PORT 환경변수가 있으면 그 값을 쓴다. 8080은 빌더에서 사용 불가)
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD python -c "import os,urllib.request; urllib.request.urlopen('http://127.0.0.1:%s/healthz' % os.environ.get('PORT','8000'), timeout=3)"

# 키(DATA_GO_KR_KEY)와 토큰(MCP_AUTH_TOKEN)은 이미지에 넣지 않고 실행 때 환경변수/시크릿으로만 받는다.
CMD ["python", "server.py"]
