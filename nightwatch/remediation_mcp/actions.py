"""The two changes, and the reading they need. Plain boto3, nothing else.

  rollback  move the alias "live" back to the version published just before the live one
  scale_up  the live version again with one step more memory, then move "live" to it

Only for the two watched functions. Nothing here deletes anything. Every change says what it
expects to find, so if something moved since the person approved it, nothing is done.
"""

import time

from nightwatch.common import aws_api
from nightwatch.common.masking import mask
from nightwatch.common.telemetry import SECRET_SETTING
from nightwatch.common.telemetry_aws import ALIAS, revision_name

ALLOWED = ("transactions", "supportloop")
REMEDIATOR_ROLE = "nightwatch-remediator"
MEMORY_STEPS = (128, 256, 512, 1024, 2048)  # MB; nothing above the last
UPDATE_TRIES = 60


class Refused(Exception):
    pass


def check_allowed(service: str) -> None:
    if service not in ALLOWED:
        raise Refused(f"{service!r} is not on the allow-list {list(ALLOWED)}")


def previous_version(versions: list[str], live: str) -> str:
    """The highest version number below the live one."""
    earlier = [v for v in versions if int(v) < int(live)]
    if not earlier:
        raise Refused(f"there is no version before the live one ({live})")
    return max(earlier, key=int)


def next_memory(now: int) -> int:
    for step in MEMORY_STEPS:
        if step > now:
            return step
    raise Refused(f"memory is already {now} MB; the most allowed is {MEMORY_STEPS[-1]} MB")


def shown(settings: dict) -> dict:
    return {
        name: "(hidden)" if SECRET_SETTING.search(name) else mask(value)
        for name, value in settings.items()
    }


class Remediator:
    def __init__(self, region: str, functions=None, sts=None, sleep=time.sleep) -> None:
        # First of all: refuse to run as anyone but the remediator role.
        aws_api.require_role(region, REMEDIATOR_ROLE, sts)
        self.functions = functions or aws_api.make_client("lambda", region)
        self.sleep = sleep

    def _alias(self, service: str) -> dict:
        return self.functions.get_alias(FunctionName=service, Name=ALIAS)

    def list_versions(self, service: str) -> dict:
        check_allowed(service)
        live = self._alias(service)["FunctionVersion"]
        arguments = {"FunctionName": service}
        versions = []
        while True:
            page = self.functions.list_versions_by_function(**arguments)
            for item in page.get("Versions", []):
                if item["Version"] == "$LATEST":
                    continue
                versions.append(
                    {
                        "version": item["Version"],
                        "revision": revision_name(service, item["Version"]),
                        "modified": item["LastModified"],
                        "memory_mb": item["MemorySize"],
                        "code_sha256": item.get("CodeSha256", ""),
                        "settings": shown(item.get("Environment", {}).get("Variables", {})),
                    }
                )
            if not page.get("NextMarker"):
                break
            arguments["Marker"] = page["NextMarker"]
        versions.sort(key=lambda v: int(v["version"]))
        return {"service": service, "live": live, "versions": versions}

    def rollback_to_previous(self, service: str, from_version: str, to_version: str) -> dict:
        check_allowed(service)
        alias = self._alias(service)
        live = alias["FunctionVersion"]
        if live != from_version:
            raise Refused(f"live is now version {live}, not {from_version}; look again")
        listed = [v["version"] for v in self.list_versions(service)["versions"]]
        target = previous_version(listed, live)
        if target != to_version:
            raise Refused(f"the previous version is {target}, not {to_version}; look again")
        self.functions.update_alias(
            FunctionName=service,
            Name=ALIAS,
            FunctionVersion=target,
            RevisionId=alias["RevisionId"],  # refused by AWS if the alias changed meanwhile
        )
        return {"service": service, "live_before": live, "live_after": target}

    def scale_up(self, service: str, from_version: str, to_memory_mb: int) -> dict:
        check_allowed(service)
        alias = self._alias(service)
        live = alias["FunctionVersion"]
        if live != from_version:
            raise Refused(f"live is now version {live}, not {from_version}; look again")
        get = self.functions.get_function_configuration
        serving = get(FunctionName=service, Qualifier=live)
        draft = get(FunctionName=service)
        memory = next_memory(serving["MemorySize"])
        if memory != to_memory_mb:
            raise Refused(f"the next step is {memory} MB, not {to_memory_mb}; look again")
        # A new version is a copy of the unpublished draft. It must be what is live, apart
        # from the settings, which are copied from live below.
        for name in ("CodeSha256", "Timeout", "Role"):
            if serving.get(name) != draft.get(name):
                raise Refused(
                    f"the unpublished draft has a different {name} from the live version: "
                    "scaling up would change more than memory"
                )
        environment = serving.get("Environment", {})
        if "Error" in environment:
            raise Refused("cannot read the live version's settings")
        self.functions.update_function_configuration(
            FunctionName=service,
            MemorySize=memory,
            Environment={"Variables": environment.get("Variables", {})},
            RevisionId=draft["RevisionId"],
        )
        self._wait_for_update(service)
        version = self.functions.publish_version(
            FunctionName=service,
            CodeSha256=serving["CodeSha256"],
            Description=f"scale up to {memory} MB, approved by a person",
        )["Version"]
        self.functions.update_alias(
            FunctionName=service,
            Name=ALIAS,
            FunctionVersion=version,
            RevisionId=alias["RevisionId"],
        )
        return {
            "service": service,
            "live_before": live,
            "live_after": version,
            "memory_mb_before": serving["MemorySize"],
            "memory_mb_after": memory,
        }

    def _wait_for_update(self, service: str) -> None:
        for _ in range(UPDATE_TRIES):
            now = self.functions.get_function_configuration(FunctionName=service)
            if now.get("LastUpdateStatus") == "Successful":
                return
            if now.get("LastUpdateStatus") == "Failed":
                raise Refused("AWS could not apply the new memory size; live was not moved")
            self.sleep(2)
        raise Refused("the update did not finish in time; live was not moved")
