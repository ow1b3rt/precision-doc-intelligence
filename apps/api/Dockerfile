FROM python:3.13-slim-bookworm
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends libreoffice-writer fonts-dejavu-core fonts-noto-core && rm -rf /var/lib/apt/lists/* \
    && useradd -m -u 10001 documents && mkdir /private && chown documents:documents /private
COPY requirements.txt alembic.ini main.py date_rules.py name_review.py ./
COPY apps/api apps/api
RUN pip install --no-cache-dir -r apps/api/requirements.txt
COPY prompts prompts
COPY scripts scripts
USER documents
