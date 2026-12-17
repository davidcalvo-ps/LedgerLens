# --- Public demo ------------------------------------------------------------
#
# With public_demo = true the stack is the public demo: the demo seeds may run
# without DEBUG (LEDGERLENS_PUBLIC_DEMO=true), visitors sign in with the
# published password, and a cron job wipes the database every night and seeds
# the two fictional organizations again (`manage.py reset_demo --yes`). The
# command refuses to delete anything while a non-demo organization exists, so
# a real staging database switched to demo mode by mistake keeps its data.
#
# The categorization model stays off or mock (variables.tf): no visitor text
# ever reaches a hosted model.

resource "random_password" "demo_password" {
  count   = var.public_demo ? 1 : 0
  length  = 24
  special = false
}

resource "render_cron_job" "demo_reset" {
  count          = var.public_demo ? 1 : 0
  name           = "${var.name}-demo-reset"
  region         = var.region
  plan           = "starter"
  schedule       = var.demo_reset_schedule
  environment_id = render_project.main.environments["staging"].id
  start_command  = "python manage.py reset_demo --yes"

  runtime_source = {
    image = {
      image_url              = "${var.image_repository}/ledgerlens-core-api"
      tag                    = var.image_tag
      registry_credential_id = local.registry_credential_id
    }
  }

  env_vars = merge(local.core_env, {
    LEDGERLENS_DEMO_PASSWORD = { value = random_password.demo_password[0].result }
  })

  # A failed reset leaves yesterday's data in place; the owner hears about it.
  notification_override = local.notify_failures

  depends_on = [render_private_service.core_api]
}
