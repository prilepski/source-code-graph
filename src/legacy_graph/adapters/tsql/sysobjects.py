"""Names that belong to SQL Server itself, not to the repository: never reported as unresolved references."""
from __future__ import annotations

SYSTEM_SCHEMAS = {"sys", "information_schema", "INFORMATION_SCHEMA".lower()}
SYSTEM_DATABASES = {"master", "msdb", "model", "tempdb"}
_PREFIXES = ("sp_", "xp_", "fn_", "dm_", "sysmail_", "dt_")
_SYSTEM_PROCS = {"sp_executesql", "sp_addextendedproperty", "sp_updateextendedproperty", "sp_dropextendedproperty", "sp_rename",
                 "sp_refreshview", "sp_refreshsqlmodule", "sp_help", "sp_helptext", "sp_who", "sp_who2", "sp_configure",
                 "sp_addlinkedserver", "sp_addlinkedsrvlogin", "sp_droplinkedsrvlogin", "sp_dropserver", "sp_addrolemember",
                 "sp_droprolemember", "sp_addlogin", "sp_adduser", "sp_grantdbaccess", "sp_xml_preparedocument",
                 "sp_xml_removedocument", "sp_getapplock", "sp_releaseapplock", "sp_oacreate", "sp_oamethod", "sp_oadestroy",
                 "sp_send_dbmail", "sp_start_job", "sp_prepare", "sp_execute", "sp_unprepare", "sp_cursoropen", "sp_depends",
                 "sp_spaceused", "sp_columns", "sp_tables", "sp_stored_procedures", "sp_fkeys", "sp_pkeys", "sp_helpindex",
                 "sp_helpconstraint", "sp_msforeachtable", "sp_msforeachdb", "sp_changedbowner", "sp_autostats"}
# built-in functions that appear schema-qualified or are table valued
_BUILTIN_FUNCTIONS = {"string_split", "openjson", "openxml", "openquery", "openrowset", "opendatasource", "generate_series",
                      "containstable", "freetexttable", "semanticsimilaritytable", "changetable", "predict", "string_agg",
                      "value", "query", "exist", "modify", "nodes"}


# SQL Server 2000 catalog views, still used by old scripts as `dbo.sysobjects`
_LEGACY_CATALOG = {"sysobjects", "sysusers", "syscolumns", "sysindexes", "syscomments", "sysdepends", "sysdatabases", "syslogins",
                   "sysfiles", "sysprocesses", "sysconstraints", "sysforeignkeys", "sysreferences", "syskeys", "systypes", "sysxlogins",
                   "sysservers", "syscurconfigs", "sysindexkeys", "sysfilegroups", "sysmembers", "syspermissions", "sysprotects"}


def is_system(parts: tuple[str, ...]) -> bool:
    """True for sys.*, INFORMATION_SCHEMA.*, objects in master/msdb/model/tempdb, sp_/xp_/fn_ system procedures and functions."""
    low = [p.casefold() for p in parts if p]
    if not low:
        return False
    name = low[-1]
    if name in _LEGACY_CATALOG and (len(low) == 1 or low[-2] in ("dbo", "")):
        return True
    if len(low) >= 2 and low[-2] in SYSTEM_SCHEMAS:
        return True
    if len(low) >= 3 and low[-3] in SYSTEM_DATABASES:
        return True
    if len(low) >= 2 and low[0] in SYSTEM_DATABASES and low[0] != "tempdb":
        return True
    if name in _SYSTEM_PROCS or name in _BUILTIN_FUNCTIONS:
        return len(low) == 1 or low[-2] in ("dbo", "sys", "")
    return name.startswith(_PREFIXES) and (len(low) == 1 or low[-2] in ("dbo", "sys", "")) and name.startswith(("sp_", "xp_", "fn_", "dm_"))
