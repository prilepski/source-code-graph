"""legacy-graph: one portable SQLite code graph across a legacy Microsoft-stack mono-repo."""

__version__ = "0.1.0"
SCHEMA_VERSION = 1          # PRAGMA user_version of the database; bump on any incompatible schema change
APPLICATION_ID = 0x4C474731  # "LGG1": PRAGMA application_id of the database
