FROM python:3.13-slim
WORKDIR /app
COPY app.py index.html ./
RUN mkdir /data && chown -R 10001:10001 /data /app
USER 10001:10001
EXPOSE 8080
CMD ["python", "-u", "app.py"]
