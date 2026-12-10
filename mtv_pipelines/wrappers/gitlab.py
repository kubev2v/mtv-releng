import logging
import urllib.parse

import requests
from config import config

logger = logging.getLogger(__name__)


def _api(host: str, project_path: str) -> str:
    project = urllib.parse.quote_plus(project_path)
    return f"{host}/api/v4/projects/{project}/merge_requests"


def _timeout() -> tuple[int, int]:
    t = config.get_timeouts()
    return (t["gitlab_mr_connect_seconds"], t["gitlab_mr_read_seconds"])


def create_mr(
    token: str,
    host: str,
    project_path: str,
    source_branch: str,
    target_branch: str,
    title: str,
    description: str,
) -> str:
    """Open a merge request via the GitLab API and return its web URL.

    Trusts the internal CA bundle rather than disabling verification (same as
    wrappers/jenkins.py): the PRIVATE-TOKEN header must not be sent over an
    unverified connection. Raises RuntimeError on a non-2xx response.
    """
    resp = requests.post(
        _api(host, project_path),
        headers={"PRIVATE-TOKEN": token},
        data={
            "source_branch": source_branch,
            "target_branch": target_branch,
            "title": title,
            "description": description,
            "remove_source_branch": "true",
        },
        verify=config.get_root_cert_path(),
        timeout=_timeout(),
    )
    if resp.status_code in (200, 201):
        return resp.json().get("web_url", "")
    raise RuntimeError(
        f"GitLab MR create failed ({resp.status_code}): {resp.text[:200]}"
    )


def open_mr_url(
    token: str, host: str, project_path: str, source_branch: str
) -> str:
    """Web URL of the open MR from *source_branch*, else ''."""
    resp = requests.get(
        _api(host, project_path),
        headers={"PRIVATE-TOKEN": token},
        params={"source_branch": source_branch, "state": "opened"},
        verify=config.get_root_cert_path(),
        timeout=_timeout(),
    )
    if resp.status_code != 200:
        raise RuntimeError(
            f"GitLab MR list failed ({resp.status_code}): {resp.text[:200]}"
        )
    mrs = resp.json()
    return mrs[0].get("web_url", "") if mrs else ""
