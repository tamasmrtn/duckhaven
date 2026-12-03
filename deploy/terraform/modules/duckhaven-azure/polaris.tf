# Everything in this file is skipped when polaris_enabled is false, which is how a
# deployment points at a catalog it already runs (polaris_external_base_url).
resource "azurerm_user_assigned_identity" "polaris" {
  count = var.polaris_enabled ? 1 : 0

  name                = "id-${var.environment}-${local.workload}-polaris-${local.name_tail}"
  resource_group_name = azurerm_resource_group.main.name
  location            = var.location
  tags                = local.tags
}

# ── Bootstrap ─────────────────────────────────────────────────────────────────

# Creates the realm and root principal in the polaris database. A manual-trigger job
# rather than part of the app: it must run exactly once against a given database, before
# the server starts, and it must be re-runnable without breaking anything.
#
# The manual deployment ran this as a one-shot container instance because Container Apps
# Jobs could not reach its Postgres. That was specific to a Consumption environment
# talking to a public endpoint -- a job in this VNet-injected environment resolves the
# private endpoint and connects, which was verified directly during the Phase 0 spike.
resource "azurerm_container_app_job" "polaris_bootstrap" {
  count = var.polaris_enabled ? 1 : 0

  name                         = "caj-${var.environment}-polaris-boot-${local.name_tail}"
  resource_group_name          = azurerm_resource_group.main.name
  location                     = var.location
  container_app_environment_id = azurerm_container_app_environment.main.id
  workload_profile_name        = local.aca_workload_profile

  replica_timeout_in_seconds = 300

  # No retries: the interesting failures here are a wrong password or an unreachable
  # database, neither of which a retry fixes, and an already-bootstrapped realm already
  # exits 0.
  replica_retry_limit = 0

  manual_trigger_config {
    parallelism              = 1
    replica_completion_count = 1
  }

  identity {
    type         = "UserAssigned"
    identity_ids = [azurerm_user_assigned_identity.polaris[0].id]
  }

  registry {
    server   = azurerm_container_registry.main.login_server
    identity = azurerm_user_assigned_identity.polaris[0].id
  }

  secret {
    name                = "postgres-password"
    key_vault_secret_id = azurerm_key_vault_secret.main["postgres-admin-password"].versionless_id
    identity            = azurerm_user_assigned_identity.polaris[0].id
  }

  secret {
    name                = "polaris-client-secret"
    key_vault_secret_id = azurerm_key_vault_secret.main["polaris-client-secret"].versionless_id
    identity            = azurerm_user_assigned_identity.polaris[0].id
  }

  template {
    container {
      name   = "bootstrap"
      image  = local.polaris_admin_tool_image
      cpu    = 0.5
      memory = "1Gi"

      # The image's own entrypoint, as in deploy/docker-compose.yml, behind a shell
      # only so the client secret is read from the environment rather than written
      # into the job definition. `exec` hands the admin tool's exit code to the job:
      # 0 also for an already-bootstrapped realm (Polaris 1.7.0+), non-zero for any
      # real failure, which then shows as a failed execution.
      command = ["/bin/sh", "-c"]
      args = [
        join(" ", [
          "exec /opt/jboss/container/java/run/run-java.sh bootstrap",
          "--realm=\"$POLARIS_REALM\"",
          "--credential=\"$POLARIS_REALM,$POLARIS_CLIENT_ID,$POLARIS_CLIENT_SECRET\"",
        ])
      ]

      env {
        name  = "POLARIS_PERSISTENCE_TYPE"
        value = "relational-jdbc"
      }

      env {
        name  = "POLARIS_PERSISTENCE_RELATIONAL_JDBC_DATABASE_TYPE"
        value = "postgresql"
      }

      env {
        name  = "QUARKUS_DATASOURCE_JDBC_URL"
        value = local.polaris_jdbc_url
      }

      env {
        name  = "QUARKUS_DATASOURCE_USERNAME"
        value = azurerm_postgresql_flexible_server.main[0].administrator_login
      }

      env {
        name        = "QUARKUS_DATASOURCE_PASSWORD"
        secret_name = "postgres-password"
      }

      # Polaris 1.8.0+ no longer creates its schema; it expects the one its default
      # `currentSchema` names to exist. Only this job creates it, as the admin login,
      # on each connection before the schema script runs; the server never needs to.
      env {
        name  = "QUARKUS_DATASOURCE_JDBC_NEW_CONNECTION_SQL"
        value = "CREATE SCHEMA IF NOT EXISTS polaris_schema"
      }

      env {
        name  = "POLARIS_REALM"
        value = var.polaris_realm
      }

      env {
        name  = "POLARIS_CLIENT_ID"
        value = local.polaris_client_id
      }

      env {
        name        = "POLARIS_CLIENT_SECRET"
        secret_name = "polaris-client-secret"
      }
    }
  }

  lifecycle {
    precondition {
      condition     = length("caj-${var.environment}-polaris-boot-${local.name_tail}") <= 32
      error_message = "Container app job name \"caj-${var.environment}-polaris-boot-${local.name_tail}\" exceeds the 32-character maximum."
    }
  }

  tags = local.tags

  depends_on = [
    azurerm_role_assignment.polaris_key_vault_secrets,
    azurerm_role_assignment.polaris_acr_pull,
    # The admin tool image has to be in the registry before the job can run it.
    null_resource.polaris_image_mirror,
  ]
}

# ── Server ────────────────────────────────────────────────────────────────────

resource "azurerm_container_app" "polaris" {
  count = var.polaris_enabled ? 1 : 0

  name                         = local.polaris_app_name
  resource_group_name          = azurerm_resource_group.main.name
  container_app_environment_id = azurerm_container_app_environment.main.id
  workload_profile_name        = local.aca_workload_profile

  # Single revision mode: there is no scenario where two Polaris versions should serve
  # the same catalog database at once.
  revision_mode = "Single"

  identity {
    type         = "UserAssigned"
    identity_ids = [azurerm_user_assigned_identity.polaris[0].id]
  }

  registry {
    server   = azurerm_container_registry.main.login_server
    identity = azurerm_user_assigned_identity.polaris[0].id
  }

  secret {
    name                = "postgres-password"
    key_vault_secret_id = azurerm_key_vault_secret.main["postgres-admin-password"].versionless_id
    identity            = azurerm_user_assigned_identity.polaris[0].id
  }

  secret {
    name                = "polaris-client-secret"
    key_vault_secret_id = azurerm_key_vault_secret.main["polaris-client-secret"].versionless_id
    identity            = azurerm_user_assigned_identity.polaris[0].id
  }

  # Internal ingress by default: reachable from inside the environment and from nowhere
  # else, which is the difference from the manual deployment that exposed Polaris
  # publicly.
  #
  # Enabling elastic compute flips this, because an agent container group runs outside
  # the environment and cannot resolve an internal-ingress app -- see local.polaris_url
  # for why a private endpoint is not an option. The listener is then public but the
  # allow rule below is the only way in, and a Container Apps ingress with any allow
  # rule denies everything unmatched.
  ingress {
    external_enabled           = var.elastic_compute_enabled
    target_port                = 8181
    transport                  = "http"
    allow_insecure_connections = false

    # Both the control plane and the agents leave through the same NAT gateway, so one
    # address covers every legitimate caller and nothing else on the internet matches.
    dynamic "ip_security_restriction" {
      for_each = var.elastic_compute_enabled ? [1] : []

      content {
        name             = "AllowDeploymentEgressOnly"
        action           = "Allow"
        ip_address_range = "${azurerm_public_ip.natgw[0].ip_address}/32"
        description      = "This deployment's NAT gateway; the control plane and its agents."
      }
    }

    traffic_weight {
      latest_revision = true
      percentage      = 100
    }
  }

  template {
    min_replicas = var.polaris_min_replicas
    max_replicas = var.polaris_max_replicas

    container {
      name   = "polaris"
      image  = local.polaris_image
      cpu    = var.polaris_cpu
      memory = var.polaris_memory

      env {
        name  = "POLARIS_PERSISTENCE_TYPE"
        value = "relational-jdbc"
      }

      env {
        name  = "POLARIS_PERSISTENCE_RELATIONAL_JDBC_DATABASE_TYPE"
        value = "postgresql"
      }

      env {
        name  = "QUARKUS_DATASOURCE_JDBC_URL"
        value = local.polaris_jdbc_url
      }

      env {
        name  = "QUARKUS_DATASOURCE_USERNAME"
        value = azurerm_postgresql_flexible_server.main[0].administrator_login
      }

      env {
        name        = "QUARKUS_DATASOURCE_PASSWORD"
        secret_name = "postgres-password"
      }

      env {
        name  = "POLARIS_REALM_CONTEXT_REALMS"
        value = var.polaris_realm
      }

      # Quarkus maps this to polaris.readiness.ignore-severe-issues. The dotted property
      # name itself is not a legal environment variable, so the mangled form is the only
      # way to set it here.
      env {
        name  = "POLARIS_READINESS_IGNORE_SEVERE_ISSUES"
        value = "true"
      }

      # Only AZURE. The bundled object store / S3 path does not exist in this
      # deployment, so no AWS credentials and no ALLOW_INSECURE_STORAGE_TYPES.
      #
      # This one cannot go through an environment variable at all: the property key
      # contains dots and quotes (polaris.features."SUPPORTED_CATALOG_STORAGE_TYPES"),
      # which Kubernetes -- and therefore Container Apps -- rejects as a variable name,
      # and Quarkus's uppercase mangling cannot reproduce the quoting. Passing it as a
      # JVM system property is the documented way round it.
      env {
        name  = "JAVA_OPTS_APPEND"
        value = "-Dpolaris.features.\"SUPPORTED_CATALOG_STORAGE_TYPES\"=[\"AZURE\"]"
      }

      # Polaris mints the ADLS SAS it vends to agents using DefaultAzureCredential.
      # Pointing that at a user-assigned identity requires the client id and nothing
      # else -- adding AZURE_TENANT_ID or AZURE_CLIENT_SECRET would divert the chain to
      # EnvironmentCredential and look for a secret that does not exist. This is what
      # replaces the manual deployment's shared service principal.
      env {
        name  = "AZURE_CLIENT_ID"
        value = azurerm_user_assigned_identity.polaris[0].client_id
      }

      # Management endpoint, on its own port. 8181 serves the catalog REST API.
      liveness_probe {
        transport = "HTTP"
        port      = 8182
        path      = "/q/health"

        # A JVM start is not instant, and killing it mid-boot produces a crash loop
        # that looks like a configuration fault.
        initial_delay           = 30
        interval_seconds        = 10
        failure_count_threshold = 5
      }

      readiness_probe {
        transport               = "HTTP"
        port                    = 8182
        path                    = "/q/health"
        interval_seconds        = 10
        failure_count_threshold = 5
        success_count_threshold = 1
      }
    }
  }

  lifecycle {
    precondition {
      condition     = length(local.polaris_app_name) <= 32
      error_message = "Container app name \"${local.polaris_app_name}\" is ${length(local.polaris_app_name)} characters; the maximum is 32."
    }
  }

  tags = local.tags

  depends_on = [
    # The schema must exist before the server connects to it.
    azurerm_container_app_job.polaris_bootstrap,
    azurerm_role_assignment.polaris_key_vault_secrets,
    azurerm_role_assignment.polaris_acr_pull,
    azurerm_role_assignment.polaris_storage_blob_data,
    azurerm_role_assignment.polaris_storage_blob_delegator,
  ]
}
