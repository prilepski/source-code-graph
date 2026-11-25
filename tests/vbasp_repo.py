"""A small classic ASP + VB6/COM + SQL repository, written to disk by `write_repo`, for the vb6-asp adapter, linker and pipeline tests.

SYNTHETIC. It is built to contain every chain the adapter is meant to follow, and a few it must refuse to follow; it is not corpus
evidence. The chain: `web/default.asp` creates `Acme.Orders` (a VB6 class of `vb/Orders.vbp`, Name="Acme"), calls `Place`, which runs an
`EXEC dbo.usp_PlaceOrder` and, through `Audit`, an `INSERT INTO dbo.Orders`; the page also reads `dbo.Customers` through an ADO helper
class defined in an include.
"""
from __future__ import annotations

from pathlib import Path

DEFAULT_ASP = """<%@ Language=VBScript %>
<!-- #include file="inc/db.asp" -->
<!-- #include virtual="/inc/util.asp" -->
<!-- #include file="inc/missing.asp" -->
<%
Option Explicit
Dim orders, rs, dict, lateObj, upload, prog
prog = Request("prog")
Set orders = Server.CreateObject("Acme.Orders")
orders.Place 42
orders.Cancel 42
Set rs = db.Execute("SELECT Id, Name FROM dbo.Customers WHERE Id = " & Request("id"))
Set dict = CreateObject("Scripting.Dictionary")
Set lateObj = CreateObject(prog)
Set upload = Server.CreateObject("Persits.Upload")
Helper
If rs.EOF Then Response.Redirect "thanks.asp?ok=1"
Response.Redirect "other.asp?x=" & Request("x")
Response.Redirect prog & ".asp"
%>
<html><body>
<form action="submit.asp" method="post"></form>
<form action="<%= prog %>.asp"></form>
<form action="http://example.org/x"></form>
<script type="text/javascript" src="js/app.js"></script>
<script src="/js/shared.js"></script>
</body></html>
"""

DB_ASP = """<%
Class cls_db
  Private conn
  Public Function Execute(sql)
    If conn Is Nothing Then Set conn = Server.CreateObject("ADODB.Connection")
    Set Execute = conn.Execute(sql)
  End Function
End Class
Dim db
Set db = New cls_db
Sub Helper()
  log "helper ran"
End Sub
%>
"""

UTIL_ASP = """<%
Sub log(msg)
  Response.Write msg
End Sub
%>
"""

FILES: dict[str, str] = {
    "web/default.asp": DEFAULT_ASP,
    "web/inc/db.asp": DB_ASP,
    "web/thanks.asp": "<html>thanks</html>\n",
    "web/submit.asp": '<!-- #include file="inc/util.asp" --><% log "submitted" %>\n',
    "web/other.asp": "<% Response.Write 1 %>\n",
    "web/js/app.js": "var a = 1;\n",
    "js/shared.js": "var b = 2;\n",
    "web/inc/util.asp": UTIL_ASP,                   # `virtual="/inc/util.asp"`: the site root is unknown, found by suffix (one match)
    "vb/Orders.vbp": 'Type=OleDll\nReference=*\\G{00020430-0000-0000-C000-000000000046}#2.0#0#C:\\Windows\\system32\\stdole2.tlb#OLE Automation\n'
                     'Class=Orders; Orders.cls\nClass=Customer; Customer.cls\nModule=Util; Util.bas\n'
                     'Name="Acme"\nExeName32="Acme.dll"\nCompatibleMode="1"\n',
    "vb/Orders.cls": """VERSION 1.0 CLASS
BEGIN
  MultiUse = -1  'True
  Persistable = 0  'NotPersistable
END
Attribute VB_Name = "Orders"
Attribute VB_GlobalNameSpace = False
Attribute VB_Creatable = True
Attribute VB_PredeclaredId = False
Attribute VB_Exposed = True
Option Explicit

Private m_cn As ADODB.Connection

Public Sub Place(ByVal OrderId As Long)
    Dim c As Customer
    Set c = New Customer
    Set m_cn = New ADODB.Connection
    m_cn.Execute "EXEC dbo.usp_PlaceOrder " & OrderId
    Audit OrderId
    c.Touch
    Log "placed"
End Sub

Private Sub Audit(ByVal id As Long)
    m_cn.Execute "INSERT INTO dbo.Orders (Id) VALUES (" & id & ")"
End Sub
""",
    "vb/Customer.cls": """VERSION 1.0 CLASS
BEGIN
  MultiUse = -1  'True
END
Attribute VB_Name = "Customer"
Attribute VB_Creatable = False
Attribute VB_Exposed = True
Public Sub Touch()
    Dim rs As ADODB.Recordset
    Set rs = CreateObject("ADODB.Recordset")
    rs.Open "SELECT * FROM dbo.Customers", m_cn
End Sub
""",
    "vb/Util.bas": """Attribute VB_Name = "Util"
Public Sub Log(ByVal msg As String)
    Debug.Print msg
End Sub
""",
    "db/schema.sql": "CREATE TABLE dbo.Customers (Id int PRIMARY KEY, Name nvarchar(50));\nGO\n"
                     "CREATE TABLE dbo.Orders (Id int PRIMARY KEY);\nGO\n"
                     "CREATE PROCEDURE dbo.usp_PlaceOrder @id int AS INSERT INTO dbo.Orders (Id) VALUES (@id);\nGO\n",
}


def write_repo(root: Path, files: dict[str, str] | None = None, *, crlf: bool = False, bom: bool = False) -> Path:
    """Write the files under `root` as bytes (so line endings are exactly what is asked for, on every platform)."""
    for rel, text in (files or FILES).items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        if crlf:
            text = text.replace("\r\n", "\n").replace("\n", "\r\n")
        data = text.encode("utf-8")
        if bom and rel.lower().endswith((".asp", ".bas", ".cls", ".vbs")):
            data = b"\xef\xbb\xbf" + data
        p.write_bytes(data)
    return root
