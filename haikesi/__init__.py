__version__ = "4.3.11"
APP_TITLE = "海克斯助手 · 纯净版"


def windows_version(release: str) -> tuple[int, int, int, int]:
    """Keep the .0 required by previous stable updaters and sort RCs just below it."""
    import re

    part = r"(?:0|[1-9][0-9]{0,4})"
    match = isinstance(release, str) and re.fullmatch(
        rf"({part})\.({part})\.({part})(?:-rc\.([1-9][0-9]{{0,4}}))?", release)
    if not match:
        raise ValueError("Invalid release number")
    major, minor, patch, rc = map(int, match.groups("0"))
    if max(major, minor, patch, rc) > 65535:
        raise ValueError("Release number outside Windows version range")
    if rc:
        # Borrow one from the three 16-bit fields, leaving the fourth for the RC number.
        previous = (major << 32 | minor << 16 | patch) - 1
        if previous < 0:
            raise ValueError("No Windows version available below 0.0.0")
        major, minor, patch = previous >> 32, previous >> 16 & 65535, previous & 65535
    return major, minor, patch, rc
