FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt gunicorn==23.0.0
COPY . .
# Même numéro que l'utilisateur claude du VPS : le dossier data/ monté lui appartient.
RUN useradd -u 1001 qcm
USER qcm
ENV QCM_DATA=/data QCM_HTTPS=1 TZ=Europe/Brussels
# Un seul processus : les compteurs anti-essais sont en mémoire. Les threads suffisent pour une classe.
CMD ["gunicorn", "-b", "0.0.0.0:8000", "--workers", "1", "--threads", "16", "--access-logfile", "-", "app:creer_app()"]
