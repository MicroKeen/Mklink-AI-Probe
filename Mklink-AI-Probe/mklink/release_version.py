"""Semantic version precedence shared by the runtime and the standalone updater."""
import re


_NUMBER = r'(0|[1-9][0-9]*)'
_IDENTIFIERS = r'[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*'
_VERSION = re.compile(rf'{_NUMBER}\.{_NUMBER}\.{_NUMBER}(?:-({_IDENTIFIERS}))?(?:\+{_IDENTIFIERS})?')


def version_key(value: str) -> tuple:
    """Return a sortable SemVer key. Build metadata does not affect precedence."""
    match = _VERSION.fullmatch(value.strip())
    if match is None:
        raise ValueError(f'unsupported version: {value}')
    major, minor, patch, prerelease = match.groups()
    identifiers = []
    if prerelease:
        for identifier in prerelease.split('.'):
            if identifier.isdecimal():
                if len(identifier) > 1 and identifier.startswith('0'):
                    raise ValueError(f'unsupported version: {value}')
                identifiers.append((0, int(identifier)))
            else:
                identifiers.append((1, identifier))
    return int(major), int(minor), int(patch), prerelease is None, tuple(identifiers)
