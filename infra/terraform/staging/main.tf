locals {
  web_origin = "https://${var.domain}"

  registry_credential_id = var.registry_username == "" ? null : render_registry_credential.images[0].id

  # Private-network addresses: a Render service is reachable by its slug.
  core_api_url = "http://${render_private_service.core_api.slug}:8000"
  ai_api_url   = "http://${render_private_service.ai_api.slug}:8100"

  # Shared by core-api (gunicorn + pre-deploy migration) and the Celery worker,
  # which runs the same image with the same settings module.
  core_env = {
    DJANGO_SETTINGS_MODULE       = { value = "config.settings.staging" }
    DJANGO_SECRET_KEY            = { value = random_password.django_secret_key.result }
    DJANGO_ALLOWED_HOSTS         = { value = var.domain }
    DJANGO_CSRF_TRUSTED_ORIGINS  = { value = local.web_origin }
    DATABASE_URL                 = { value = render_postgres.main.connection_info.internal_connection_string }
    POSTGRES_SSLMODE             = { value = var.postgres_sslmode }
    REDIS_URL                    = { value = render_keyvalue.redis.connection_info.internal_connection_string }
    AI_API_URL                   = { value = local.ai_api_url }
    AI_API_INTERNAL_TOKEN        = { value = random_password.ai_api_token.result }
    LEDGERLENS_IMPORT_STORE      = { value = "database" }
    LEDGERLENS_JOBS_MAX_ATTEMPTS = { value = tostring(var.jobs_max_attempts) }
    LEDGERLENS_VERSION           = { value = var.image_tag }
    LEDGERLENS_PUBLIC_DEMO       = { value = tostring(var.public_demo) }
  }

  # Failed deploys, crashed instances and failed cron runs e-mail the owner.
  notify_failures = {
    notifications_to_send = "failure"
  }
}

resource "render_project" "main" {
  name = var.name
  environments = {
    staging = {
      name             = "staging"
      protected_status = "unprotected"
      network_isolated = true
    }
  }
}

# --- Data -------------------------------------------------------------------

resource "render_postgres" "main" {
  name           = "${var.name}-postgres"
  region         = var.region
  plan           = var.postgres_plan
  version        = var.postgres_version
  disk_size_gb   = var.postgres_disk_gb
  database_name  = "ledgerlens"
  database_user  = "ledgerlens"
  environment_id = render_project.main.environments["staging"].id
  # No access from outside Render: only the services on the private network.
  ip_allow_list = []
}

# Celery broker. noeviction: an evicted message would silently drop a job
# (the beat dispatcher re-sends due jobs, but only after their lease expires).
resource "render_keyvalue" "redis" {
  name              = "${var.name}-redis"
  region            = var.region
  plan              = "starter"
  max_memory_policy = "noeviction"
  environment_id    = render_project.main.environments["staging"].id
  ip_allow_list     = []
}

# --- Secrets ----------------------------------------------------------------

resource "random_password" "django_secret_key" {
  length  = 64
  special = false
}

resource "random_password" "ai_api_token" {
  length  = 48
  special = false
}

resource "render_registry_credential" "images" {
  count      = var.registry_username == "" ? 0 : 1
  name       = "${var.name}-registry"
  registry   = "GITHUB"
  username   = var.registry_username
  auth_token = var.registry_token
}

# --- Services ---------------------------------------------------------------

# Internal only: core-api is its sole caller and it has no route to the data
# stores (ADR 0001).
resource "render_private_service" "ai_api" {
  name           = "${var.name}-ai-api"
  region         = var.region
  plan           = var.service_plan
  num_instances  = 1
  environment_id = render_project.main.environments["staging"].id

  runtime_source = {
    image = {
      image_url              = "${var.image_repository}/ledgerlens-ai-api"
      tag                    = var.image_tag
      registry_credential_id = local.registry_credential_id
    }
  }

  env_vars = {
    LEDGERLENS_ENV        = { value = "staging" }
    LEDGERLENS_VERSION    = { value = var.image_tag }
    AI_API_INTERNAL_TOKEN = { value = random_password.ai_api_token.result }
    AI_PROVIDER           = { value = var.ai_provider }
  }
}

# Private as well: browsers reach it only through the web service's /api/
# proxy, so session and CSRF cookies stay on one origin.
resource "render_private_service" "core_api" {
  name           = "${var.name}-core-api"
  region         = var.region
  plan           = var.service_plan
  num_instances  = 1
  environment_id = render_project.main.environments["staging"].id
  # A failed migration stops the release before any new code serves traffic.
  pre_deploy_command         = "python manage.py migrate --noinput"
  max_shutdown_delay_seconds = 30
  notification_override      = local.notify_failures

  runtime_source = {
    image = {
      image_url              = "${var.image_repository}/ledgerlens-core-api"
      tag                    = var.image_tag
      registry_credential_id = local.registry_credential_id
    }
  }

  env_vars = local.core_env

  depends_on = [render_private_service.ai_api]
}

# One instance only: it also runs Celery beat, which must not run twice.
resource "render_background_worker" "worker" {
  name           = "${var.name}-worker"
  region         = var.region
  plan           = var.service_plan
  num_instances  = 1
  environment_id = render_project.main.environments["staging"].id
  start_command  = "celery -A config worker --beat --schedule /tmp/celerybeat-schedule --concurrency 2 --loglevel INFO"
  # Acks are late: a job cut off by a deploy is redelivered and its lease decides.
  max_shutdown_delay_seconds = 60
  notification_override      = local.notify_failures

  runtime_source = {
    image = {
      image_url              = "${var.image_repository}/ledgerlens-core-api"
      tag                    = var.image_tag
      registry_credential_id = local.registry_credential_id
    }
  }

  env_vars = local.core_env

  depends_on = [render_private_service.core_api]
}

resource "render_web_service" "web" {
  name                  = "${var.name}-web"
  region                = var.region
  plan                  = var.service_plan
  num_instances         = 1
  environment_id        = render_project.main.environments["staging"].id
  health_check_path     = "/healthz"
  notification_override = local.notify_failures

  runtime_source = {
    image = {
      image_url              = "${var.image_repository}/ledgerlens-web"
      tag                    = var.image_tag
      registry_credential_id = local.registry_credential_id
    }
  }

  custom_domains = [{ name = var.domain }]

  env_vars = {
    PORT         = { value = "8080" }
    CORE_API_URL = { value = local.core_api_url }
  }

  depends_on = [render_private_service.core_api]
}
