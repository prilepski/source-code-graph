"""A small SSDT-style repository for the tsql adapter tests: two projects (Shop, Billing), orphan files, loose scripts.

Shop references Billing across databases through the SQLCMD variable $(OtherDb) (default Billing). Everything that must NOT
resolve is there on purpose: a missing procedure, an unknown database, a linked server, an unset variable, system objects.
"""
from __future__ import annotations

from pathlib import Path

MSB = 'xmlns="http://schemas.microsoft.com/developer/msbuild/2003"'

FILES: dict[str, str] = {
    "db/Shop.sqlproj": f"""<Project DefaultTargets="Build" {MSB}>
  <PropertyGroup><Name>Shop</Name></PropertyGroup>
  <ItemGroup>
    <Build Include="Tables\\Customers.sql" /><Build Include="Tables\\Orders.sql" /><Build Include="Tables\\OrderLines.sql" />
    <Build Include="Tables\\Orders_History.sql" /><Build Include="Views\\OrderSummary.sql" />
    <Build Include="Functions\\fnOrderTotal.sql" /><Build Include="Functions\\fnLines.sql" />
    <Build Include="StoredProcedures\\usp_SaveOrder.sql" /><Build Include="StoredProcedures\\usp_Audit.sql" />
    <Build Include="Triggers\\trg_Orders.sql" />
    <PostDeploy Include="Script.PostDeployment1.sql" />
    <SqlCmdVariable Include="OtherDb"><DefaultValue>Billing</DefaultValue></SqlCmdVariable>
    <SqlCmdVariable Include="Env"><DefaultValue>dev</DefaultValue></SqlCmdVariable>
  </ItemGroup>
</Project>
""",
    "db/Tables/Customers.sql": "CREATE TABLE [dbo].[Customers] (\n  [CustomerId] INT IDENTITY(1,1) NOT NULL PRIMARY KEY,\n  [Name] NVARCHAR(100) NOT NULL,\n  [Email] NVARCHAR(200) NULL\n);\n",
    "db/Tables/Orders.sql": """CREATE TABLE [dbo].[Orders] (
  [OrderId] INT NOT NULL,
  [CustomerId] INT NOT NULL,
  [Total] MONEY NOT NULL DEFAULT (0),
  [Created] DATETIME2 NOT NULL DEFAULT (SYSUTCDATETIME()),
  CONSTRAINT [PK_Orders] PRIMARY KEY CLUSTERED ([OrderId]),
  CONSTRAINT [FK_Orders_Customers] FOREIGN KEY ([CustomerId]) REFERENCES [dbo].[Customers] ([CustomerId]),
  PERIOD FOR SYSTEM_TIME ([Created], [Created])
) WITH (SYSTEM_VERSIONING = ON (HISTORY_TABLE = [dbo].[Orders_History]));
""",
    "db/Tables/OrderLines.sql": "CREATE TABLE dbo.OrderLines (LineId INT NOT NULL, OrderId INT NOT NULL, Qty INT NOT NULL);\nGO\nALTER TABLE dbo.OrderLines WITH CHECK ADD CONSTRAINT FK_OL_O FOREIGN KEY (OrderId) REFERENCES dbo.Orders (OrderId);\n",
    "db/Tables/Orders_History.sql": "CREATE TABLE dbo.Orders_History (OrderId INT NOT NULL, CustomerId INT NOT NULL, Total MONEY NOT NULL, Created DATETIME2 NOT NULL);\n",
    "db/Views/OrderSummary.sql": "CREATE VIEW dbo.OrderSummary AS\nSELECT o.OrderId, c.Name, dbo.fnOrderTotal(o.OrderId) AS Total\nFROM dbo.Orders o JOIN dbo.Customers c ON c.CustomerId = o.CustomerId;\n",
    "db/Functions/fnOrderTotal.sql": "CREATE FUNCTION dbo.fnOrderTotal (@id INT) RETURNS MONEY AS\nBEGIN\n  RETURN (SELECT SUM(Qty) FROM dbo.OrderLines WHERE OrderId = @id);\nEND\n",
    "db/Functions/fnLines.sql": "CREATE FUNCTION dbo.fnLines (@id INT) RETURNS TABLE AS RETURN (SELECT * FROM dbo.OrderLines WHERE OrderId = @id);\n",
    "db/StoredProcedures/usp_SaveOrder.sql": """CREATE PROCEDURE dbo.usp_SaveOrder @CustomerId INT, @Total MONEY AS
BEGIN
  SET NOCOUNT ON;
  CREATE TABLE #work (OrderId INT);
  WITH recent AS (SELECT OrderId FROM dbo.Orders WHERE Created > DATEADD(day, -1, SYSUTCDATETIME()))
  INSERT INTO #work SELECT OrderId FROM recent;
  INSERT INTO dbo.Orders (OrderId, CustomerId, Total) VALUES (1, @CustomerId, @Total);
  UPDATE c SET c.Email = NULL FROM dbo.Customers c WHERE c.CustomerId = @CustomerId;
  SELECT x.Id FROM [$(OtherDb)].dbo.Invoices x;
  SELECT l.* FROM dbo.fnLines(1) l;
  EXEC dbo.usp_Audit @Kind = 'ORDER';
  EXEC dbo.usp_Missing;
  SELECT * FROM sys.objects;
  EXEC sp_executesql N'SELECT * FROM dbo.OrderLines WHERE OrderId = 1';
  SELECT * FROM LinkedSrv.RemoteDb.dbo.Things;
  SELECT * FROM [$(Unset)].dbo.T;
  SELECT * FROM UnknownDb.dbo.Foreign1;
END
""",
    "db/StoredProcedures/usp_Audit.sql": "CREATE PROCEDURE dbo.usp_Audit @Kind NVARCHAR(20) AS INSERT INTO dbo.Orders_History (OrderId, CustomerId, Total, Created) SELECT 0, 0, 0, SYSUTCDATETIME();\n",
    "db/Triggers/trg_Orders.sql": "CREATE TRIGGER dbo.trg_Orders ON dbo.Orders AFTER UPDATE AS\nBEGIN\n  UPDATE dbo.Customers SET Name = Name;\nEND\n",
    "db/Script.PostDeployment1.sql": ":r .\\seed\\data.sql\n:r .\\seed\\missing.sql\n:r $(Unset)\\x.sql\nGO\nEXEC dbo.usp_Audit @Kind = '$(Env)';\n",
    "db/seed/data.sql": "INSERT INTO dbo.Customers (Name) VALUES ('a');\nINSERT INTO dbo.Customers (Name) VALUES ('b');\n",
    "db/Orphan/Loose.sql": "CREATE PROCEDURE dbo.usp_Orphan AS SELECT * FROM dbo.Customers;\n",
    "db/Orphan/CustomersDup.sql": "CREATE TABLE dbo.Customers (CustomerId INT);\n",
    "other/Billing.sqlproj": f"""<Project {MSB}><PropertyGroup><Name>Billing</Name></PropertyGroup>
  <ItemGroup><Build Include="Invoices.sql" /></ItemGroup></Project>""",
    "other/Invoices.sql": "CREATE TABLE dbo.Invoices (Id INT NOT NULL, Amount MONEY NULL);\n",
    "scripts/adhoc.sql": "USE Shop\nGO\nSELECT * FROM dbo.Customers;\nSELECT * FROM dbo.Nothing;\nEXEC dbo.usp_Audit 'x';\n",
    "scripts/readme.txt": "not sql\n",
}


def write_repo(root: Path, extra: dict[str, str | bytes] | None = None) -> Path:
    for rel, content in {**FILES, **(extra or {})}.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(content if isinstance(content, bytes) else content.encode("utf-8"))
    return root
