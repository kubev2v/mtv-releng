import yaml

CONFIG = "mtv_pipelines/config/config.yaml"


def read_config() -> dict:
    with open(CONFIG, "rb") as f:
        data = yaml.safe_load(f)
    if data:
        return data
    raise RuntimeError("Failed to read config file")


def _parse_simple(var_name: str):
    conf = read_config()
    var = conf.get(var_name)
    if var:
        return var
    raise RuntimeError(f'Couldn\'t find "{var_name}" in config')


def get_name() -> dict:
    return _parse_simple("operator_name")


def get_mtv_versions() -> dict:
    return _parse_simple("versions")


def get_mtv_repositories() -> dict:
    return _parse_simple("repositories")


def get_mtv_cutoff_version() -> str:
    return _parse_simple("mtv_cutoff_version")


def get_mtv_fbc_repo() -> str:
    return _parse_simple("fbc_repo")


def get_mtv_branches() -> list[str]:
    return _parse_simple("branches")


def get_git_name() -> str:
    return _parse_simple("git_name")


def get_git_email() -> str:
    return _parse_simple("git_email")


def get_git_label() -> str:
    return _parse_simple("git_label")


def get_fbc_component_url() -> str:
    return _parse_simple("fbc_component_url")


def get_fbc_component_name() -> str:
    return _parse_simple("fbc_component_name")


def get_cpe_version_init() -> str:
    return _parse_simple("mtv_cpe_version_init")


def get_cmp_mappings() -> dict:
    return _parse_simple("cmp_mappings")


def get_raw_mappings() -> dict:
    return _parse_simple("raw_mappings")


def get_dev_preview_namespace() -> str:
    return _parse_simple("dev_preview_namespace")


def get_release_namespace() -> str:
    return _parse_simple("release_namespace")


def get_iib_max_commits() -> int:
    return _parse_simple("iib_max_commits")


def get_fbc_pr_max_retries() -> int:
    return _parse_simple("fbc_pr_max_retries")


def get_fbc_pr_refresh_seconds() -> int:
    return _parse_simple("fbc_pr_refresh_seconds")


def get_slack_api() -> str:
    return _parse_simple("slack_api")


def get_slack_builds_channel() -> str:
    return _parse_simple("slack_builds_channel")


def get_slack_errors_channel() -> str:
    return _parse_simple("slack_errors_channel")


def get_templates_dir() -> str:
    return _parse_simple("templates_dir")


def get_jira_url() -> str:
    return _parse_simple("jira_issues")


def get_jira_fixed_in_build_webhook_url() -> str:
    return _parse_simple("jira_fixed_in_build_webhook_url")


def get_commit_character_limit() -> int:
    return _parse_simple("commit_character_limit")


def get_cluster_mappings() -> dict:
    return _parse_simple("cluster_mappings")


def get_upgrade_from_versions() -> dict:
    # Optional: overrides the computed upgrade-from version for releases where
    # it can't be derived (e.g. major cutovers like 5.0 -> from 2.12).
    return read_config().get("upgrade_from_versions", {})


def get_storage_offload_clusters() -> dict:
    return _parse_simple("storage_offload_clusters")


def get_root_cert_path() -> str:
    return _parse_simple("root_cert_path")


def get_jenkins_url() -> str:
    return _parse_simple("jenkins_url")


def get_allowed_project_keys() -> list[str]:
    return _parse_simple("allowed_project_keys")


def get_jenkins_wait_refresh_seconds() -> int:
    return _parse_simple("jenkins_wait_refresh_seconds")


def get_jenkins_analyzer_url() -> str:
    return _parse_simple("jenkins_analyzer_url")


def get_slack_failure_mentions() -> list[str]:
    return _parse_simple("slack_failure_mentions")


def get_db_path() -> str:
    return _parse_simple("db_path")


def get_ui_cluster_mapping() -> dict:
    return _parse_simple("ui_cluster_mapping")


def get_tier1_jobs() -> dict:
    return _parse_simple("tier1_jobs")


def get_hyperv_gate_jobs() -> dict:
    # Missing/empty map disables the optional Hyper-V gate; tier1_jobs
    # stays mandatory (an empty tier1_jobs is a broken config).
    return read_config().get("hyperv_gate_jobs") or {}


def get_vddk_gate_jobs() -> dict:
    # Missing/empty map disables the optional VDDK gate.
    return read_config().get("vddk_gate_jobs") or {}


def get_weekly_gates() -> dict:
    return _parse_simple("weekly_gates")


def get_latest_iib_state_path() -> str:
    return _parse_simple("latest_iib_state_path")


def get_release_conf_path() -> str:
    return _parse_simple("release_conf_path")


def get_component_arg_mappings() -> dict:
    # Bundle sync: upstream component name -> Containerfile-downstream ARG name,
    # derived from the `arg` field on cmp_mappings entries that carry one.
    return {
        entry["upstream"]: entry["arg"]
        for entry in get_cmp_mappings().values()
        if entry.get("upstream") and entry.get("arg")
    }


def get_images_conf_path() -> str:
    return _parse_simple("images_conf_path")


def get_btrfs_sync() -> dict:
    return _parse_simple("btrfs_sync")


def get_bundle_sync() -> dict:
    return _parse_simple("bundle_sync")


def get_konflux_stream() -> dict:
    return _parse_simple("konflux_stream")


def get_dep_bump() -> dict:
    return _parse_simple("dep_bump")


def get_cve_triage() -> dict:
    return _parse_simple("cve_triage")


def get_dev_preview_marker() -> str:
    return _parse_simple("dev_preview_marker")


def get_release_conf_version_keys() -> dict:
    return _parse_simple("release_conf_version_keys")


def get_timeouts() -> dict:
    return _parse_simple("timeouts")


def get_konflux_clusters() -> dict:
    return _parse_simple("konflux_clusters")


def get_onboard_component() -> dict:
    return _parse_simple("onboard_component")
