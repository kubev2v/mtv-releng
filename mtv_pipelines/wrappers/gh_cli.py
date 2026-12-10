import json
import logging
import re
import subprocess

from mtv_pipelines.auth import auth

COMMAND = ["gh"]
AUTOMATION_LABEL = "automation"

logger = logging.getLogger(__name__)


class GHCLI:
    def __init__(self, cwd: str):
        self.cmd = COMMAND.copy()
        self.cwd = cwd

    def __exec__(self):
        logger.info(f"Executing {self.cmd}")
        result = subprocess.run(
            self.cmd,
            capture_output=True,
            cwd=self.cwd,
        )
        try:
            result.check_returncode()
            logger.debug(f"{self.cmd} output: {result.stdout}")
            return result.stdout
        except subprocess.CalledProcessError:
            err = result.stderr.decode("utf-8")
            raise RuntimeError(err)

    def auth(self):
        self.cmd = [
            "echo",
            f"${auth.GITHUB_TOKEN}",
            "|",
            "gh",
            "auth",
            "login",
            "-p",
            "https",
            "-h",
            "github.com",
            "--with-token",
        ]
        self.__exec__()

        self.cmd = ["gh", "auth", "setup-git"]
        self.__exec__()

    # Example: gh pr list --head "2.10.2" --label "automation" --json url
    def list_pr(self, branch: str, label: str = AUTOMATION_LABEL):
        self.cmd = COMMAND.copy()
        self.cmd.extend(
            [
                "pr",
                "list",
                "--head",
                branch,
                "--label",
                label,
                "--json",
                "url",
            ]
        )
        return json.loads(self.__exec__())

    # Example:
    # gh pr create --title "$version" --base main --head bump-branch --body "" --label automation
    def create_pr(
        self,
        title: str,
        label: str = AUTOMATION_LABEL,
        body: str = "",
        target_branch: str = "main",
        head_branch: str = "",
    ):
        self.cmd = COMMAND.copy()
        self.cmd.extend(
            [
                "pr",
                "create",
                "--title",
                title,
                "--base",
                target_branch,
                "--body",
                body,
                "--label",
                label,
            ]
        )
        if head_branch:
            self.cmd.extend(["--head", head_branch])
        logger.debug(
            f"Creating PR '{title}' with '{body}' targeting '{target_branch}' with label '{label}'"
        )
        output = self.__exec__()

        # Match any GitHub PR URL, e.g. https://github.com/kubev2v/forklift/pull/123
        pattern = r"https://github\.com/[\w.-]+/[\w.-]+/pull/\d+"
        match = re.search(pattern, str(output))

        if match:
            return match.group(0)
        raise RuntimeError(f"Couldn't extract PR URL from {output}")

    # Example:
    # gh pr list --repo kubev2v/forklift --base main --state open --json number,headRefName,title
    def list_open_prs_for_base(
        self, base: str, repo: str, limit: int = 50
    ) -> list[dict]:
        self.cmd = COMMAND.copy()
        self.cmd.extend(
            [
                "pr",
                "list",
                "--repo",
                repo,
                "--base",
                base,
                "--state",
                "open",
                "--json",
                "number,headRefName,title",
                "--limit",
                str(limit),
            ]
        )
        return json.loads(self.__exec__())

    # Example:
    # gh pr create --repo kubev2v/forklift --title t --body b --base main --head bump
    def create_pr_for_repo(
        self, repo: str, title: str, body: str, base: str, head: str
    ) -> str:
        """Create the PR and return its URL ('' if gh printed none)."""
        self.cmd = COMMAND.copy()
        self.cmd.extend(
            [
                "pr",
                "create",
                "--repo",
                repo,
                "--title",
                title,
                "--body",
                body,
                "--base",
                base,
                "--head",
                head,
            ]
        )
        output = self.__exec__()
        match = re.search(r"https://github\.com/[\w.-]+/[\w.-]+/pull/\d+", str(output))
        return match.group(0) if match else ""

    # Example:
    # gh pr list --repo kubev2v/mtv-fbc --head onboard-x --state open --json url
    def open_pr_url(self, repo: str, head: str) -> str:
        """URL of the open PR from *head* on *repo*, else ''."""
        self.cmd = COMMAND.copy()
        self.cmd.extend(
            [
                "pr",
                "list",
                "--repo",
                repo,
                "--head",
                head,
                "--state",
                "open",
                "--json",
                "url",
            ]
        )
        prs = json.loads(self.__exec__())
        return prs[0].get("url", "") if prs else ""

    # Example:
    # gh pr edit dep-bump-2.12-x --repo kubev2v/forklift --body b
    def edit_pr_body(self, repo: str, head: str, body: str) -> None:
        self.cmd = COMMAND.copy()
        self.cmd.extend(["pr", "edit", head, "--repo", repo, "--body", body])
        self.__exec__()

    # Example:
    # gh pr checks --json=name,state https://github.com/kubev2v/mtv-fbc/pull/123
    def list_pr_checks(self, pr_url: str):
        self.cmd = COMMAND.copy()
        self.cmd.extend(["pr", "checks", "--json=name,state", pr_url])
        return json.loads(self.__exec__())

    # Example:
    # gh pr comment $pr_url --body "/retest forklift-fbc-comp-prod-v420-on-pull-request"
    def comment_on_pr(self, pr_url: str, body: str):
        self.cmd = COMMAND.copy()
        self.cmd.extend(["pr", "comment", pr_url, "--body", body])
        self.__exec__()
