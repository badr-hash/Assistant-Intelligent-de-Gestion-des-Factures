terraform {
  required_version = ">= 1.5.0"

  required_providers {
    kubernetes = {
      source  = "hashicorp/kubernetes"
      version = "~> 2.38"
    }
  }
}

variable "deployment_environment" {
  type    = string
  default = "development"
}

variable "image" {
  type    = string
  default = "invoiceflow:latest"
}

variable "namespace" {
  type    = string
  default = "invoiceflow"
}

provider "kubernetes" {
  config_path = pathexpand("~/.kube/config")
}

resource "kubernetes_namespace_v1" "invoiceflow" {
  metadata {
    name = var.namespace
  }
}

resource "kubernetes_persistent_volume_claim_v1" "invoiceflow" {
  metadata {
    name      = "invoiceflow-data"
    namespace = kubernetes_namespace_v1.invoiceflow.metadata[0].name
  }

  spec {
    access_modes = ["ReadWriteOnce"]

    resources {
      requests = {
        storage = "5Gi"
      }
    }
  }
}

resource "kubernetes_deployment" "invoiceflow" {
  metadata {
    name      = "invoiceflow"
    namespace = kubernetes_namespace_v1.invoiceflow.metadata[0].name
    labels = {
      app         = "invoiceflow"
      environment = var.deployment_environment
    }
  }

  spec {
    replicas = 1
    selector {
      match_labels = {
        app = "invoiceflow"
      }
    }
    template {
      metadata {
        labels = {
          app = "invoiceflow"
        }
      }
      spec {
        container {
          name              = "web"
          image             = var.image
          image_pull_policy = "IfNotPresent"

          port {
            container_port = 8000
          }

          env {
            name = "DATABASE_URL"
            value_from {
              secret_key_ref {
                name = "invoiceflow-app"
                key  = "database-url"
              }
            }
          }

          env {
            name = "PREDICTION_API_KEY"
            value_from {
              secret_key_ref {
                name = "invoiceflow-app"
                key  = "prediction-api-key"
              }
            }
          }

          env {
            name = "ADMIN_EMAIL"
            value_from {
              secret_key_ref {
                name = "invoiceflow-app"
                key  = "admin-email"
              }
            }
          }

          env {
            name = "ADMIN_PASSWORD_HASH"
            value_from {
              secret_key_ref {
                name = "invoiceflow-app"
                key  = "admin-password-hash"
              }
            }
          }

          env {
            name = "SECRET_KEY"
            value_from {
              secret_key_ref {
                name = "invoiceflow-app"
                key  = "secret-key"
              }
            }
          }

          env {
            name  = "UPLOADS_DIR"
            value = "/app/persistent/uploads"
          }

          env {
            name  = "PREDICTION_HISTORY_DB_PATH"
            value = "/app/persistent/prediction_history.sqlite"
          }

          volume_mount {
            name       = "invoiceflow-data"
            mount_path = "/app/persistent"
          }

          readiness_probe {
            http_get {
              path = "/metrics"
              port = 8000
            }
            initial_delay_seconds = 5
            period_seconds        = 10
          }

          liveness_probe {
            http_get {
              path = "/metrics"
              port = 8000
            }
            initial_delay_seconds = 15
            period_seconds        = 20
          }
        }

        volume {
          name = "invoiceflow-data"
          persistent_volume_claim {
            claim_name = kubernetes_persistent_volume_claim_v1.invoiceflow.metadata[0].name
          }
        }
      }
    }
  }
}

resource "kubernetes_service" "invoiceflow" {
  metadata {
    name      = "invoiceflow"
    namespace = kubernetes_namespace_v1.invoiceflow.metadata[0].name
  }

  spec {
    selector = {
      app = "invoiceflow"
    }

    port {
      port        = 80
      target_port = 8000
    }

    type = "ClusterIP"
  }
}
