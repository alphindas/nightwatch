"""Values kept in AWS Systems Manager Parameter Store. Only used when the service is told a
parameter name; otherwise nothing here runs and boto's library is never even loaded.

Why: Lambda runs several copies of a service and replaces them often. Something changed while
the service runs has to be written where every copy can read it. Each copy reads it again at
most every few seconds. (Each service has its own copy of this file, so it can be built alone.)
"""

import json
import time
import uuid

REFRESH_SECONDS = 5


def parameter_client(region: str):
    import botocore.session  # only needed in the cloud
    from botocore.config import Config

    # Short waits: a request must not hang because Parameter Store is slow.
    config = Config(connect_timeout=2, read_timeout=2, retries={"mode": "standard"})
    return botocore.session.get_session().create_client("ssm", region_name=region, config=config)


def read_secret(client, name: str) -> str:
    return client.get_parameter(Name=name, WithDecryption=True)["Parameter"]["Value"]


class SharedFlags:
    """Keeps this copy's failure switches the same as the ones in the parameter."""

    def __init__(self, chaos, client, name: str, clock=time.monotonic) -> None:
        self.chaos = chaos
        self.client = client
        self.name = name
        self.clock = clock
        self.checked: float | None = None  # when the parameter was last read
        self.reset_id = ""  # changes on every reset, so each copy resets once

    def refresh(self, force: bool = False) -> None:
        """Read the parameter, unless that was done in the last few seconds."""
        now = self.clock()
        if not force and self.checked is not None and now - self.checked < REFRESH_SECONDS:
            return
        self.checked = now  # also after a failure, so a broken store is not hammered
        try:
            text = self.client.get_parameter(Name=self.name)["Parameter"]["Value"]
        except self.client.exceptions.ParameterNotFound:
            return  # never written: everything is as it started
        stored = json.loads(text)
        if stored["reset"] != self.reset_id:
            self.chaos.reset()  # also frees what this copy had piled up
            self.reset_id = stored["reset"]
        self.chaos.update(stored["flags"])

    def save(self, reset: bool = False) -> None:
        """Write this copy's switches for the others to pick up."""
        if reset:
            self.reset_id = uuid.uuid4().hex
        value = json.dumps({"flags": self.chaos.current.model_dump(), "reset": self.reset_id})
        self.client.put_parameter(Name=self.name, Value=value, Type="String", Overwrite=True)
