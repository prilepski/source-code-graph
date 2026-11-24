# Each sample: name -> dict(sql, reads, writes, execs)  (lowercase last identifier part; real tables/procs only)
S = {}

def add(name, sql, reads=(), writes=(), execs=()):
    S[name] = dict(sql=sql, reads=set(reads), writes=set(writes), execs=set(execs))

add("01_simple_proc", """
CREATE PROCEDURE [dbo].[usp_GetOrder] @OrderId INT AS
BEGIN
  SET NOCOUNT ON;
  SELECT o.OrderId, c.Name
  FROM dbo.Orders o INNER JOIN [dbo].[Customers] c ON c.Id = o.CustomerId
  WHERE o.OrderId = @OrderId;
END
""", reads={"orders", "customers"})

add("02_dml_trycatch_exec", """
CREATE PROCEDURE dbo.usp_SaveOrder @CustomerId INT, @Total MONEY, @NewId INT OUTPUT
AS
BEGIN
  BEGIN TRY
    BEGIN TRANSACTION;
    INSERT INTO dbo.Orders (CustomerId, Total) VALUES (@CustomerId, @Total);
    SET @NewId = SCOPE_IDENTITY();
    UPDATE dbo.Customers SET LastOrderId = @NewId WHERE Id = @CustomerId;
    DELETE FROM dbo.OrderDraft WHERE CustomerId = @CustomerId;
    EXEC dbo.usp_WriteAudit @Kind = 'ORDER', @Id = @NewId;
    COMMIT;
  END TRY
  BEGIN CATCH
    IF @@TRANCOUNT > 0 ROLLBACK;
    THROW;
  END CATCH
END
""", writes={"orders", "customers", "orderdraft"}, execs={"usp_writeaudit"})

add("03_cte_window_temp", """
CREATE PROCEDURE dbo.usp_Report AS
BEGIN
  CREATE TABLE #t (Id INT, Amt MONEY);
  WITH x AS (
    SELECT CustomerId, SUM(Total) AS Amt, ROW_NUMBER() OVER (PARTITION BY CustomerId ORDER BY MAX(Created) DESC) rn
    FROM dbo.Orders GROUP BY CustomerId
  )
  INSERT INTO #t SELECT CustomerId, Amt FROM x WHERE rn = 1;
  SELECT t.*, c.Name FROM #t t JOIN dbo.Customers c ON c.Id = t.Id;
  DROP TABLE #t;
END
""", reads={"orders", "customers"})

add("04_merge", """
CREATE PROCEDURE dbo.usp_Upsert AS
BEGIN
  MERGE dbo.Inventory AS tgt
  USING (SELECT ProductId, Qty FROM dbo.Staging) AS src
  ON tgt.ProductId = src.ProductId
  WHEN MATCHED THEN UPDATE SET tgt.Qty = src.Qty
  WHEN NOT MATCHED BY TARGET THEN INSERT (ProductId, Qty) VALUES (src.ProductId, src.Qty)
  WHEN NOT MATCHED BY SOURCE THEN DELETE
  OUTPUT $action, inserted.ProductId INTO dbo.InventoryLog (Act, ProductId);
END
""", reads={"staging"}, writes={"inventory", "inventorylog"})

add("05_dynamic_sql", """
CREATE PROCEDURE dbo.usp_Dyn @tbl SYSNAME AS
BEGIN
  DECLARE @sql NVARCHAR(MAX) = N'SELECT * FROM ' + QUOTENAME(@tbl) + N' WHERE 1=1';
  EXEC (@sql);
  EXEC sp_executesql @sql;
  SELECT COUNT(*) FROM dbo.Orders;
END
""", reads={"orders"}, execs={"sp_executesql"})

add("06_inline_tvf_apply", """
CREATE FUNCTION dbo.fn_OrderLines (@OrderId INT)
RETURNS TABLE
AS RETURN (
  SELECT l.* FROM dbo.OrderLines l CROSS APPLY dbo.fn_Price(l.ProductId) p WHERE l.OrderId = @OrderId
);
""", reads={"orderlines"}, execs={"fn_price"})

add("07_scalar_fn", """
CREATE FUNCTION dbo.fn_Total (@OrderId INT) RETURNS MONEY
AS
BEGIN
  DECLARE @r MONEY;
  SELECT @r = SUM(Amount) FROM dbo.OrderLines WHERE OrderId = @OrderId;
  RETURN ISNULL(@r, 0);
END
""", reads={"orderlines"})

add("08_trigger", """
CREATE TRIGGER dbo.trg_Orders_Audit ON dbo.Orders AFTER INSERT, UPDATE
AS
BEGIN
  SET NOCOUNT ON;
  INSERT INTO dbo.OrdersAudit (OrderId, ChangedAt) SELECT i.OrderId, GETDATE() FROM inserted i;
END
""", writes={"ordersaudit"})

add("09_view_xdb_linked", """
CREATE VIEW dbo.vw_Cross AS
SELECT a.Id, b.Name, l.Code
FROM AQS.dbo.Orders a
JOIN OtherDb.dbo.Customers b ON b.Id = a.CustomerId
JOIN [LINKSRV].[RemoteDb].[dbo].[Codes] l ON l.Id = a.CodeId
""", reads={"orders", "customers", "codes"})

add("10_create_table", """
CREATE TABLE [dbo].[Orders] (
  [OrderId] INT IDENTITY(1,1) NOT NULL,
  [CustomerId] INT NOT NULL,
  [Total] MONEY NOT NULL CONSTRAINT DF_Orders_Total DEFAULT (0),
  [Created] DATETIME2(3) NOT NULL DEFAULT (SYSUTCDATETIME()),
  [Doubled] AS ([Total] * 2) PERSISTED,
  CONSTRAINT [PK_Orders] PRIMARY KEY CLUSTERED ([OrderId] ASC),
  CONSTRAINT [FK_Orders_Customers] FOREIGN KEY ([CustomerId]) REFERENCES [dbo].[Customers] ([Id])
) ON [PRIMARY];
""", reads={"customers"}, writes={"orders"})

add("11_alter_fk", """
ALTER TABLE dbo.OrderLines WITH CHECK ADD CONSTRAINT FK_OL_Orders FOREIGN KEY (OrderId) REFERENCES dbo.Orders (OrderId);
""", reads={"orders"}, writes={"orderlines"})

add("12_index", """
CREATE NONCLUSTERED INDEX IX_Orders_Cust ON dbo.Orders (CustomerId) INCLUDE (Total) WHERE Total > 0 WITH (FILLFACTOR = 90);
""", writes={"orders"})

add("13_cursor", """
CREATE PROCEDURE dbo.usp_Cur AS
BEGIN
  DECLARE @id INT;
  DECLARE c CURSOR LOCAL FAST_FORWARD FOR SELECT Id FROM dbo.Customers WHERE Active = 1;
  OPEN c; FETCH NEXT FROM c INTO @id;
  WHILE @@FETCH_STATUS = 0
  BEGIN
    EXEC dbo.usp_Process @id;
    FETCH NEXT FROM c INTO @id;
  END
  CLOSE c; DEALLOCATE c;
END
""", reads={"customers"}, execs={"usp_process"})

add("14_sqlcmd_vars", """
:setvar OtherDb AQS_Other
:r .\\Includes\\common.sql
CREATE VIEW dbo.vw_Sqlcmd AS
SELECT f.Id FROM [$(OtherDb)].dbo.Foo f JOIN $(DefaultSchema).Bar b ON b.Id = f.Id
""", reads={"foo", "bar"})

add("15_pivot", """
CREATE VIEW dbo.vw_Pivot AS
SELECT * FROM (SELECT CustomerId, Yr, Total FROM dbo.Orders) s
PIVOT (SUM(Total) FOR Yr IN ([2023], [2024])) p
""", reads={"orders"})

add("16_update_from_output", """
CREATE PROCEDURE dbo.usp_Upd AS
BEGIN
  UPDATE o SET o.Total = l.Sum
  OUTPUT deleted.OrderId, deleted.Total INTO dbo.OrderHistory (OrderId, OldTotal)
  FROM dbo.Orders o JOIN (SELECT OrderId, SUM(Amount) Sum FROM dbo.OrderLines GROUP BY OrderId) l ON l.OrderId = o.OrderId;
END
""", reads={"orderlines"}, writes={"orders", "orderhistory"})

add("17_tvp_table_var", """
CREATE PROCEDURE dbo.usp_Bulk @ids dbo.IdList READONLY AS
BEGIN
  DECLARE @tv TABLE (Id INT PRIMARY KEY);
  INSERT INTO @tv SELECT Id FROM @ids;
  SELECT c.* FROM dbo.Customers c JOIN @tv t ON t.Id = c.Id;
END
""", reads={"customers"})

add("18_hints_into_truncate", """
CREATE PROCEDURE dbo.usp_Etl AS
BEGIN
  TRUNCATE TABLE dbo.Stage;
  SELECT TOP (100) PERCENT * INTO dbo.Snapshot FROM dbo.Orders WITH (NOLOCK) OPTION (RECOMPILE);
  INSERT dbo.Stage WITH (TABLOCK) (Id) SELECT Id FROM dbo.Customers (NOLOCK);
END
""", reads={"orders", "customers"}, writes={"stage", "snapshot"})

add("19_if_exists_raiserror", """
CREATE PROCEDURE dbo.usp_Guard @Id INT AS
BEGIN
  IF EXISTS (SELECT 1 FROM dbo.Orders WHERE OrderId = @Id)
    UPDATE dbo.Orders SET Flag = 1 WHERE OrderId = @Id;
  ELSE
    RAISERROR('Order %d not found', 16, 1, @Id) WITH NOWAIT;
END
""", reads={"orders"}, writes={"orders"})

add("20_synonym_sequence", """
CREATE SYNONYM dbo.RemoteOrders FOR OtherDb.dbo.Orders;
GO
CREATE SEQUENCE dbo.seq_Order AS INT START WITH 1 INCREMENT BY 1;
GO
CREATE PROCEDURE dbo.usp_Seq AS INSERT INTO dbo.Orders (OrderId) VALUES (NEXT VALUE FOR dbo.seq_Order);
""", writes={"orders"}, reads={"seq_order"})

add("21_xml_methods", """
CREATE PROCEDURE dbo.usp_Xml @x XML AS
BEGIN
  SELECT t.c.value('(@id)[1]', 'int') AS Id FROM @x.nodes('/root/item') AS t(c);
  SELECT o.OrderId, (SELECT l.Sku FROM dbo.OrderLines l WHERE l.OrderId = o.OrderId FOR XML PATH('i'), TYPE) FROM dbo.Orders o FOR XML PATH('o'), ROOT('r');
END
""", reads={"orderlines", "orders"})

add("22_type_schema_grant", """
CREATE SCHEMA sales AUTHORIZATION dbo;
GO
CREATE TYPE dbo.IdList AS TABLE (Id INT NOT NULL PRIMARY KEY);
GO
GRANT EXECUTE ON dbo.usp_GetOrder TO [AppRole];
""")

add("23_exec_forms", """
CREATE PROCEDURE dbo.usp_Calls AS
BEGIN
  DECLARE @rc INT;
  EXEC @rc = dbo.usp_A @p1 = 1, @p2 = 'x';
  EXECUTE [dbo].[usp_B] 1, 2;
  EXEC AQS.dbo.usp_C;
  INSERT INTO dbo.Result EXEC dbo.usp_D;
END
""", writes={"result"}, execs={"usp_a", "usp_b", "usp_c", "usp_d"})

add("24_openrowset_query", """
CREATE VIEW dbo.vw_Remote AS
SELECT * FROM OPENQUERY(LINKSRV, 'SELECT 1 AS x') q
UNION ALL SELECT Id FROM dbo.Local
""", reads={"local"})

add("25_modern_functions", """
CREATE PROCEDURE dbo.usp_Modern AS
BEGIN
  SELECT STRING_AGG(c.Name, ',') WITHIN GROUP (ORDER BY c.Name) AS Names,
         IIF(COUNT(*) > 0, 1, 0) AS HasRows, TRY_CONVERT(INT, MAX(c.Code)) AS Code,
         FORMAT(GETDATE(), 'yyyy-MM-dd') AS D
  FROM dbo.Customers c
  OUTER APPLY (SELECT TOP 1 * FROM dbo.Orders o WHERE o.CustomerId = c.Id ORDER BY o.Created DESC) lo;
END
""", reads={"customers", "orders"})

add("26_case_nested_batches", """
CREATE PROCEDURE dbo.usp_Case @m INT AS
BEGIN
  SELECT CASE WHEN @m = 1 THEN (SELECT COUNT(*) FROM dbo.Orders)
              WHEN @m = 2 THEN (SELECT COUNT(*) FROM dbo.Customers) ELSE 0 END;
  WAITFOR DELAY '00:00:01';
  GOTO done;
  done: RETURN;
END
""", reads={"orders", "customers"})
