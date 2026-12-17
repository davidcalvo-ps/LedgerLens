output "web_url" {
  description = "Public staging URL (after the DNS CNAME points at web_onrender_url)."
  value       = local.web_origin
}

output "web_onrender_url" {
  description = "Render's own URL of the web service; the CNAME target for var.domain."
  value       = render_web_service.web.url
}

output "postgres_id" {
  description = "Managed PostgreSQL instance (backups and restores in the Render dashboard)."
  value       = render_postgres.main.id
}

output "service_ids" {
  description = "Render service IDs, for deploy hooks and log lookups."
  value = {
    web      = render_web_service.web.id
    core_api = render_private_service.core_api.id
    ai_api   = render_private_service.ai_api.id
    worker   = render_background_worker.worker.id
  }
}

output "demo_password" {
  description = "Password of every demo account (public demo only; published on purpose, rotated by replacing random_password.demo_password)."
  value       = var.public_demo ? random_password.demo_password[0].result : null
  sensitive   = true
}

output "demo_smoke_command" {
  description = "Outside-in check of the public demo (scripts/demo_smoke.py)."
  value       = var.public_demo ? "DEMO_SMOKE_PASSWORD=$(terraform output -raw demo_password) python3 scripts/demo_smoke.py ${local.web_origin} --expect-version ${var.image_tag}" : null
}
