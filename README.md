# ARES

ARES is a Django application for managing Terraform and Ansible scripts and running project pipelines.

## Features

- Shared script library for Terraform and Ansible files, with upload metadata and tag-based organisation.
- Project workspaces that combine reusable library scripts with project-specific uploads in ordered Terraform and Ansible stages.
- Pipeline execution modes for full runs, Terraform-only runs, Ansible-only runs, and Terraform destroy operations.
- Asynchronous background execution with Celery, including run history, per-step logs, status tracking, and cancel support.
- Project collaboration controls with owner, viewer, and run permissions for shared access.
- Supporting file storage for project assets such as inventories, variables, and other pipeline dependencies.
- Dashboard and project views for monitoring recent runs, script counts, project access, and pipeline state.
- Local deployment support with Docker Compose for the app stack and `kind`-based Kubernetes manifests/scripts for single-stack or multi-cluster setups.

## Requirements

- Docker
- Docker Compose
- Python 3.11+ (for local non-Docker runs and helper scripts)
- `kubectl` and `kind` (for Kubernetes deployments)
- Terraform and Ansible (for pipeline execution/integration testing)

## Quick start (Docker)

1. Ensure `.env` exists (see the values already checked in).
2. Build and start the services:

```sh
docker compose up --build
```

The web app runs at `http://localhost:8000`.

## Example `.env`

```sh
AWS_ACCESS_KEY_ID=your_key_id
AWS_SECRET_ACCESS_KEY=your_secret_key
AWS_DEFAULT_REGION=ap-southeast-1
DJANGO_SUPERUSER_USERNAME=admin
DJANGO_SUPERUSER_EMAIL=admin@example.com
DJANGO_SUPERUSER_PASSWORD=change_me
DB_HOST=mariadb
DB_NAME=ares
DB_USER=ares_user
DB_PASSWORD=ares_pass
DB_PORT=3306
CELERY_BROKER_URL=amqp://guest:guest@rabbitmq:5672//
ALLOWED_HOSTS=localhost,127.0.0.1,0.0.0.0
MYSQL_DATABASE=ares
MYSQL_USER=ares_user
MYSQL_PASSWORD=your_password
MYSQL_ROOT_PASSWORD=your_root_password
EMAIL_BACKEND=django.core.mail.backends.smtp.EmailBackend
EMAIL_HOST=smtp.gmail.com
EMAIL_PORT=587
EMAIL_HOST_USER=youremail@gmail.com
EMAIL_HOST_PASSWORD="password"
EMAIL_USE_TLS=True
DEFAULT_FROM_EMAIL="ARES <youremail@gmail.com>"
```

For host-based runs (outside Docker), use host-reachable values, for example:

```sh
DB_HOST=127.0.0.1
CELERY_BROKER_URL=amqp://guest:guest@127.0.0.1:5672//
```

## Services

- `web`: Django app (runs migrations and creates a superuser on startup).
- `celery`: background worker for pipelines.
- `mariadb`: database.
- `rabbitmq`: Celery broker.

## Database charset

The MariaDB service mounts `docker/mariadb/00-init-charset.sql` to set:

```sh
ALTER DATABASE ares CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
```

MariaDB runs init scripts only on first initialization. If the MariaDB volume already exists, run the SQL manually or recreate the volume.

## Kubernetes (local)

The repository uses `kind`-based scripts for Kubernetes local deployments.

### Single stack deployment

Deploy one stack in namespace `ares`:

```sh
k8s/deploy-single.sh
```

Access it:

```sh
kubectl port-forward -n ares svc/web 8000:8000
```

Teardown the single stack manually by deleting namespace/resources as needed.

### Multi-subnet deployment (5 clusters)

Deploy five isolated kind clusters with autoscaling manifests:

```sh
k8s/deploy-multi-subnet.sh
```

Teardown:

```sh
k8s/teardown-multi-subnet.sh
```

Switch contexts (helper):

```sh
k8s/switch-context.sh
```

Notes:

- `k8s/deploy-single.sh` applies `k8s/ares-single.yaml`.
- `k8s/deploy-multi-subnet.sh` applies `k8s/ares-autoscale.yaml`.
- Both scripts create/update the `ares-env` secret from your env file.
- Multi-subnet deploy may install metrics-server and Kubernetes dashboard unless disabled via script env vars.

## Local development (optional)

If you want to run without Docker:

1. Create and activate a virtual environment.
2. Install dependencies:

```sh
pip install -r requirements.txt
```

3. Set local env vars (`DB_HOST`, `DB_NAME`, `DB_USER`, `DB_PASSWORD`, `DB_PORT`, `CELERY_BROKER_URL`).
4. Run migrations:

```sh
python manage.py migrate
```

5. Start Django:

```sh
python manage.py runserver
```

6. Start Celery worker (separate terminal):

```sh
celery -A ares worker -l info
```

## Pipeline integration test

The full pipeline integration test uses Django + Celery + Terraform + Ansible and expects MySQL/MariaDB + RabbitMQ.

Run:

```sh
scripts/run-pipeline-integration-test.sh
```

Useful env overrides:

- `VENV_DIR` (default: `./venv`)
- `DB_HOST`, `DB_NAME`, `DB_USER`, `DB_PASSWORD`, `DB_PORT`
- `CELERY_BROKER_URL`
- `ANSIBLE_PLAYBOOK_FILE` (default: `generic_baseline_py_docker.yml`)
- `PIPELINE_TIMEOUT_SECONDS`
