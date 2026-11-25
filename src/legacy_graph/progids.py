"""COM ProgIDs that ship with Windows, IIS, Office and the common Microsoft data and XML stacks.

A script that calls `CreateObject("ADODB.Connection")` uses a component nobody in the repository defines: that is expected, not a gap.
The list is by prefix (case-insensitive, whole dotted segments), so `MSXML2.DOMDocument.6.0` is covered by `MSXML2`. It is deliberately
conservative: a third-party component such as `Persits.Upload` or `JMail.Message` is not here, and stays visible as an unresolved ProgID.
"""
from __future__ import annotations

import re

# first segment (the library part of `Library.Class`) -> canonical spelling
_LIBRARIES = {
    "scripting": "Scripting", "adodb": "ADODB", "adox": "ADOX", "jro": "JRO", "msxml": "MSXML", "msxml2": "MSXML2",
    "wscript": "WScript", "cdo": "CDO", "cdonts": "CDONTS", "mswc": "MSWC", "excel": "Excel", "word": "Word", "outlook": "Outlook",
    "access": "Access", "powerpoint": "PowerPoint", "winhttp": "WinHttp", "shell": "Shell", "microsoft": "Microsoft",
    "scriptlet": "Scriptlet", "internetexplorer": "InternetExplorer", "htmlfile": "htmlfile", "wbemscripting": "WbemScripting",
    "adsystem": "ADSystem", "ads": "ADs", "ldap": "LDAP", "vbscript": "VBScript", "system": "System", "dao": "DAO",
    "msscriptcontrol": "MSScriptControl", "mapi": "MAPI", "wia": "WIA",
}
_NOT_SYSTEM: set[str] = set()                                 # libraries kept out on purpose (third-party look-alikes), none yet
_MICROSOFT_PREFIXES = ("microsoft.xmldom", "microsoft.xmlhttp", "microsoft.jet", "microsoft.ace", "microsoft.windows",
                       "microsoft.update", "microsoft.visualbasic", "microsoft.sqlserver")
_KNOWN_SPELLINGS = {n.casefold(): n for n in (
    "Scripting.Dictionary", "Scripting.FileSystemObject", "Scripting.Encoder", "ADODB.Connection", "ADODB.Recordset", "ADODB.Command",
    "ADODB.Stream", "ADOX.Catalog", "MSXML2.DOMDocument", "MSXML2.ServerXMLHTTP", "MSXML2.XMLHTTP", "MSXML2.FreeThreadedDOMDocument",
    "Microsoft.XMLDOM", "Microsoft.XMLHTTP", "WScript.Shell", "WScript.Network", "Shell.Application", "CDO.Message", "CDONTS.NewMail",
    "MSWC.BrowserType", "MSWC.AdRotator", "MSWC.Counters", "MSWC.MyInfo", "MSWC.NextLink", "MSWC.ContentRotator", "MSWC.PermissionChecker",
    "Excel.Application", "Word.Application", "Outlook.Application", "WinHttp.WinHttpRequest.5.1", "Msxml2.DOMDocument.6.0")}
_ADSYSTEMINFO = {"adsysteminfo", "wscript.shell", "wscript.network"}
_VERSION_SUFFIX = re.compile(r"^(.*?)\.(\d+(?:\.\d+)*)$")


def library(progid: str) -> str:
    return progid.strip().split(".", 1)[0].casefold()


def is_system(progid: str) -> bool:
    """True for a component of Windows, IIS, Office, ADO/ADOX/DAO, MSXML, CDO, WScript and the .NET `System.*` COM-visible classes."""
    p = progid.strip().casefold()
    if not p:
        return False
    lib = p.split(".", 1)[0]
    if lib in _NOT_SYSTEM:
        return False
    if lib == "microsoft":
        return p.startswith(_MICROSOFT_PREFIXES)
    return lib in _LIBRARIES or p in _ADSYSTEMINFO


def display_name(progid: str) -> str:
    """The spelling used for a ProgID's node name when no VB6 project defines it: the library part in its usual case, the rest as written.
    Keeps node properties identical however many scripts spell the same ProgID differently."""
    p = progid.strip()
    if p.casefold() in _KNOWN_SPELLINGS:
        return _KNOWN_SPELLINGS[p.casefold()]
    head, sep, tail = p.partition(".")
    canon = _LIBRARIES.get(head.casefold())
    if canon:
        return canon + sep + tail
    return p


def strip_version(progid: str) -> str | None:
    """`Acme.Orders.1` -> `Acme.Orders` (the versioned ProgID VB6 registers next to the version-independent one); None when there is none."""
    m = _VERSION_SUFFIX.match(progid.strip())
    return m.group(1) if m and "." in m.group(1) else None
