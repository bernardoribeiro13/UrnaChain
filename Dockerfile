FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir cryptography
COPY urnachain ./urnachain
COPY main.py setup.py ./
EXPOSE 8000
ENTRYPOINT ["python", "main.py", "--port", "8000", "--host", "0.0.0.0", "--no-browser"]
