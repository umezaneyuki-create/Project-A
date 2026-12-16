FROM python:3.14-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 DJANGO_SETTINGS_MODULE=core.public_demo.cloud
WORKDIR /app
COPY requirements.txt core/public_demo/requirements-public.txt ./
RUN pip install --no-cache-dir -r requirements.txt -r requirements-public.txt
COPY config config
COPY core core
RUN mkdir /assets && cp -R core/static/. /assets/ && groupadd -g 1000 render && useradd -u 10001 -G render -M demo
USER 10001
CMD ["python","-m","core.public_demo.launch"]
