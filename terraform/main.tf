# Resilient CI on mixed capacity: EKS-side sketch for the two CI tiers.
#
# This is a clean, plausible sketch, not a deployable root module.
# It defines the variables and locals that describe the two Karpenter
# capacity tiers used by the case study, so the shape of the rollout
# is reviewable as code:
#
#   - spot-ci:      cheap, interruptible, for short retry-safe jobs
#   - ondemand-ci:  stable, full price, for long or stateful jobs
#
# The matching Karpenter manifests live in ../k8s/nodepools/ and are
# normally rendered from these same values (for example with a small
# template step or a kubernetes_manifest resource in a real module).
# No provider credentials or account specific values belong in this
# file; pass them in through your own backend and variable files.

terraform {
  required_version = ">= 1.5"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = ">= 5.0"
    }
  }
}

# ---------------------------------------------------------------------------
# Cluster level inputs
# ---------------------------------------------------------------------------

variable "cluster_name" {
  description = "Name of the existing EKS cluster that hosts the CI runners."
  type        = string
  default     = "ci-platform"
}

variable "node_iam_role_name" {
  description = "IAM role Karpenter attaches to CI nodes (instance profile source)."
  type        = string
  default     = "ci-node-role"
}

variable "tags" {
  description = "Tags applied to every resource in this sketch."
  type        = map(string)
  default = {
    workload = "gitlab-ci"
    repo     = "resilient-ci-capacity"
  }
}

# ---------------------------------------------------------------------------
# Tier definitions
#
# The two tiers differ in exactly the ways the case study cares about:
# capacity type, the taint that enforces placement, and the cost guardrail
# expressed as a CPU limit on the pool.
# ---------------------------------------------------------------------------

variable "ci_tiers" {
  description = "The two CI capacity tiers and their placement contract."
  type = map(object({
    capacity_type = string       # "spot" or "on-demand"
    taint_key     = string       # node taint key used for placement
    taint_value   = string       # node taint value runners must tolerate
    cpu_limit     = number       # Karpenter spec.limits.cpu cost guardrail
    runner_tag    = string       # GitLab runner tag that selects this tier
    description   = string
  }))

  default = {
    spot = {
      capacity_type = "spot"
      taint_key     = "capacity"
      taint_value   = "spot"
      cpu_limit     = 500
      runner_tag    = "ci-short"
      description   = "Short, stateless, retry-safe jobs. Interruptions are expected and cheap."
    }
    ondemand = {
      capacity_type = "on-demand"
      taint_key     = "capacity"
      taint_value   = "on-demand"
      cpu_limit     = 200
      runner_tag    = "ci-long"
      description   = "Long or stateful jobs. No interruptions; sized and budgeted as the minority tier."
    }
  }
}

variable "instance_families" {
  description = "Instance families Karpenter may pick from, spread for capacity safety."
  type        = list(string)
  default     = ["c7i", "c6i", "m7i", "m6i"]
}

variable "availability_zones" {
  description = "Zones the CI pools may run in. Multiple zones protect the on-demand tier from a single-zone capacity crunch."
  type        = list(string)
  default     = ["us-west-2a", "us-west-2b", "us-west-2c"]
}

# ---------------------------------------------------------------------------
# Locals: one flat view the manifest rendering step can consume
# ---------------------------------------------------------------------------

locals {
  tiers = {
    for name, tier in var.ci_tiers : name => merge(tier, {
      nodepool_name = "${name}-ci"
      labels = {
        "ci-tier"     = name
        "capacity"    = tier.taint_value
        "workload"    = "gitlab-ci"
        "cluster"     = var.cluster_name
      }
    })
  }
}

# ---------------------------------------------------------------------------
# Outputs: handy when wiring this sketch into a real module
# ---------------------------------------------------------------------------

output "ci_tiers" {
  description = "Resolved tier definitions, including labels and pool names."
  value       = local.tiers
}

output "runner_tag_map" {
  description = "GitLab runner tag to capacity type, the placement contract in one line."
  value = {
    for name, tier in var.ci_tiers : tier.runner_tag => tier.capacity_type
  }
}
