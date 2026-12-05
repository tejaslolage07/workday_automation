"""Parse a Workday job-posting URL."""
from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import urlparse

_LOCALE_RE = re.compile(r"^[a-z]{2}-[A-Z]{2}$")
HOST_RE = re.compile(r"^([a-z0-9-]+)\.wd\d+\.myworkdayjobs\.com$", re.I)


class UnsupportedUrl(ValueError):
    pass


@dataclass(frozen=True)
class JobRef:
    url: str
    host: str
    tenant: str
    site: str
    locale: str | None
    job_path: str

    @property
    def cxs_url(self) -> str:
        return f"https://{self.host}/wday/cxs/{self.tenant}/{self.site}/job/{self.job_path}"


def parse_job_url(url: str) -> JobRef:
    url = url.strip()
    p = urlparse(url)
    if p.scheme != "https" or not HOST_RE.match(p.netloc or ""):
        raise UnsupportedUrl("Expected a link like https://<company>.wd5.myworkdayjobs.com/<site>/job/...")
    parts = [x for x in p.path.split("/") if x]
    locale = parts[0] if parts and _LOCALE_RE.match(parts[0]) else None
    rest = parts[1:] if locale else parts
    if "job" not in rest or not rest or rest[0] == "job":
        raise UnsupportedUrl("That Workday link does not point at a specific job posting (no /job/ section).")
    job_parts = rest[rest.index("job") + 1:]
    if job_parts and job_parts[-1] in ("apply", "applyManually"):
        job_parts = [x for x in job_parts if x not in ("apply", "applyManually")]
    if not job_parts:
        raise UnsupportedUrl("That Workday link does not contain a job id.")
    return JobRef(url, p.netloc, p.netloc.split(".")[0], rest[0], locale, "/".join(job_parts))
