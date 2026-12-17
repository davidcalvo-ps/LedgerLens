# Plans the staging stack against mocked providers: no cloud account or
# credentials needed, so CI runs it on every change (`terraform test`).

mock_provider "render" {
  mock_resource "render_postgres" {
    defaults = {
      connection_info = {
        internal_connection_string = "postgresql://ledgerlens:dbsecret@dpg-staging-a/ledgerlens"
      }
    }
  }
  mock_resource "render_keyvalue" {
    defaults = {
      connection_info = {
        internal_connection_string = "redis://red-staging:6379"
      }
    }
  }
  mock_resource "render_private_service" {
    defaults = {
      slug = "ledgerlens-staging-svc"
    }
  }
}

mock_provider "random" {
  mock_resource "random_password" {
    defaults = {
      result = "generatedsecretvalue0123456789generatedsecretvalue0123456789abcd"
    }
  }
}

variables {
  domain           = "staging.ledgerlens.example"
  image_repository = "ghcr.io/example"
  image_tag        = "f929513aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
}

run "wires_the_services_together" {
  command = apply

  assert {
    condition     = render_private_service.core_api.env_vars["DATABASE_URL"].value == "postgresql://ledgerlens:dbsecret@dpg-staging-a/ledgerlens" && render_private_service.core_api.env_vars["POSTGRES_SSLMODE"].value == "require"
    error_message = "core-api must use the managed PostgreSQL private connection string over TLS"
  }
  assert {
    condition     = render_private_service.core_api.env_vars["DJANGO_SETTINGS_MODULE"].value == "config.settings.staging"
    error_message = "core-api must load the staging settings"
  }
  assert {
    condition     = render_private_service.core_api.env_vars["DJANGO_ALLOWED_HOSTS"].value == "staging.ledgerlens.example" && render_private_service.core_api.env_vars["DJANGO_CSRF_TRUSTED_ORIGINS"].value == "https://staging.ledgerlens.example"
    error_message = "core-api must accept only the staging host and its https origin"
  }
  assert {
    condition     = render_private_service.core_api.pre_deploy_command == "python manage.py migrate --noinput"
    error_message = "migrations must run before each core-api release"
  }
  assert {
    condition     = render_background_worker.worker.env_vars == render_private_service.core_api.env_vars && render_background_worker.worker.num_instances == 1
    error_message = "the worker must run with exactly core-api's settings, as a single instance (beat)"
  }
  assert {
    condition     = render_private_service.core_api.env_vars["LEDGERLENS_IMPORT_STORE"].value == "database"
    error_message = "uploads must go to PostgreSQL: core-api and the worker share no disk"
  }
  assert {
    condition     = render_private_service.core_api.env_vars["AI_API_INTERNAL_TOKEN"].value == render_private_service.ai_api.env_vars["AI_API_INTERNAL_TOKEN"].value && length(render_private_service.ai_api.env_vars["AI_API_INTERNAL_TOKEN"].value) >= 32
    error_message = "core-api and ai-api must share one generated token of at least 32 characters"
  }
  assert {
    condition     = render_private_service.ai_api.env_vars["AI_PROVIDER"].value == "off" && render_private_service.ai_api.env_vars["LEDGERLENS_ENV"].value == "staging"
    error_message = "staging starts with the model switched off"
  }
  assert {
    condition     = render_web_service.web.env_vars["CORE_API_URL"].value == "http://ledgerlens-staging-svc:8000" && render_web_service.web.health_check_path == "/healthz"
    error_message = "the web service must proxy /api/ to core-api on the private network"
  }
  assert {
    condition     = contains([for d in render_web_service.web.custom_domains : d.name], "staging.ledgerlens.example")
    error_message = "the web service must serve the staging domain"
  }
  assert {
    condition     = length(render_postgres.main.ip_allow_list) == 0 && length(render_keyvalue.redis.ip_allow_list) == 0
    error_message = "PostgreSQL and Key Value must refuse connections from outside Render"
  }
  assert {
    condition     = render_keyvalue.redis.max_memory_policy == "noeviction"
    error_message = "the Celery broker must never evict messages"
  }
  assert {
    condition     = render_private_service.core_api.runtime_source.image.tag == var.image_tag && render_background_worker.worker.runtime_source.image.tag == var.image_tag && render_web_service.web.runtime_source.image.tag == var.image_tag && render_private_service.ai_api.runtime_source.image.tag == var.image_tag
    error_message = "every service must run the same commit"
  }
  assert {
    condition     = length(render_registry_credential.images) == 0 && render_web_service.web.runtime_source.image.registry_credential_id == null
    error_message = "public images need no registry credential"
  }
}

run "private_images_use_a_registry_credential" {
  command = plan

  variables {
    registry_username = "example"
    registry_token    = "read-only-token"
  }

  assert {
    condition     = length(render_registry_credential.images) == 1
    error_message = "a registry user creates one credential"
  }
}

run "mock_model_can_be_chosen" {
  command = plan

  variables {
    ai_provider = "mock"
  }

  assert {
    condition     = render_private_service.ai_api.env_vars["AI_PROVIDER"].value == "mock"
    error_message = "ai_provider=mock reaches ai-api"
  }
}

run "refuses_a_hosted_model" {
  command = plan

  variables {
    ai_provider = "hosted"
  }

  expect_failures = [var.ai_provider]
}

run "refuses_mutable_image_tags" {
  command = plan

  variables {
    image_tag = "latest"
  }

  expect_failures = [var.image_tag]
}

run "refuses_plain_text_database_connections" {
  command = plan

  variables {
    postgres_sslmode = "disable"
  }

  expect_failures = [var.postgres_sslmode]
}

run "refuses_a_url_as_domain" {
  command = plan

  variables {
    domain = "https://staging.ledgerlens.example/"
  }

  expect_failures = [var.domain]
}

run "staging_is_not_a_public_demo_by_default" {
  command = apply

  assert {
    condition     = length(render_cron_job.demo_reset) == 0 && length(random_password.demo_password) == 0 && output.demo_password == null
    error_message = "a plain staging stack has no demo reset job and no demo password"
  }
  assert {
    condition     = render_private_service.core_api.env_vars["LEDGERLENS_PUBLIC_DEMO"].value == "false"
    error_message = "the demo seeds must stay locked outside the public demo"
  }
  assert {
    condition     = render_private_service.core_api.notification_override.notifications_to_send == "failure" && render_background_worker.worker.notification_override.notifications_to_send == "failure" && render_web_service.web.notification_override.notifications_to_send == "failure"
    error_message = "failed deploys and crashes must notify the owner"
  }
}

run "public_demo_resets_every_night_with_the_api_image" {
  command = apply

  variables {
    public_demo = true
    ai_provider = "mock"
  }

  assert {
    condition     = render_private_service.core_api.env_vars["LEDGERLENS_PUBLIC_DEMO"].value == "true" && render_background_worker.worker.env_vars == render_private_service.core_api.env_vars
    error_message = "core-api and the worker must know they run the public demo"
  }
  assert {
    condition     = render_cron_job.demo_reset[0].start_command == "python manage.py reset_demo --yes" && render_cron_job.demo_reset[0].schedule == "0 4 * * *"
    error_message = "the reset job must run reset_demo nightly"
  }
  assert {
    condition     = render_cron_job.demo_reset[0].runtime_source.image.image_url == "ghcr.io/example/ledgerlens-core-api" && render_cron_job.demo_reset[0].runtime_source.image.tag == var.image_tag
    error_message = "the reset job must run the deployed core-api image"
  }
  assert {
    condition     = render_cron_job.demo_reset[0].env_vars["DJANGO_SETTINGS_MODULE"].value == "config.settings.staging" && render_cron_job.demo_reset[0].env_vars["DATABASE_URL"].value == render_private_service.core_api.env_vars["DATABASE_URL"].value && render_cron_job.demo_reset[0].env_vars["LEDGERLENS_PUBLIC_DEMO"].value == "true"
    error_message = "the reset job must use core-api's settings and database"
  }
  assert {
    condition     = render_cron_job.demo_reset[0].env_vars["LEDGERLENS_DEMO_PASSWORD"].value == output.demo_password && length(output.demo_password) >= 16 && !contains(keys(render_private_service.core_api.env_vars), "LEDGERLENS_DEMO_PASSWORD")
    error_message = "only the reset job gets the demo password (at least 16 characters)"
  }
  assert {
    condition     = render_cron_job.demo_reset[0].notification_override.notifications_to_send == "failure"
    error_message = "a failed reset must notify the owner"
  }
  assert {
    condition     = strcontains(output.demo_smoke_command, "scripts/demo_smoke.py https://staging.ledgerlens.example --expect-version ${var.image_tag}")
    error_message = "the smoke command must target the public origin and the deployed commit"
  }
}

run "refuses_a_malformed_reset_schedule" {
  command = plan

  variables {
    public_demo         = true
    demo_reset_schedule = "nightly"
  }

  expect_failures = [var.demo_reset_schedule]
}
