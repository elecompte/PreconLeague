FROM python:3.13-slim
WORKDIR /app
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt
COPY app.py index.html league_bot.py ./
RUN mkdir /data && chown -R 10001:10001 /data /app
USER 10001:10001
EXPOSE 8080
CMD ["python", "-u", "app.py"]
