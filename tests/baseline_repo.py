"""The fixture repository for the agent baseline (designs/agent-baseline.md): one small mono-repo `shop` with a database project (SQL), three .NET
projects and the iBATIS maps the .NET code uses, plus a vendor SQL file.

Everything here is source text. The graph is built from it by the real adapters (project-build, tsql, xml, codegraph) and the link stage, so every
citation can be checked against a real line of a real file.

Layout (what calls what):

    Web/OrderController.Post  ->  Orders/OrderService.Place  ->  Orders/OrderRepository.Save   -> ibatis Orders.SaveOrder -> usp_SaveOrder -> Orders
                                  Orders/OrderService.Find   ->  Orders/OrderRepository.Get    -> ibatis Orders.GetOrder  -> OrderSummary -> Orders
                                  Web/ReportJob.Run          ->  Orders/OrderRepository.Archive-> ibatis Orders.ArchiveOrder (maps to nothing: dbo.OrdersArchive is not defined)
    Billing/InvoiceWriter.Write (no reference to Orders; calls nothing in Orders)
"""
from __future__ import annotations

from pathlib import Path

import tsql_repo

MSB = 'xmlns="http://schemas.microsoft.com/developer/msbuild/2003"'


def _csproj(assembly: str, files: list[str], refs: list[str] = ()) -> str:
    items = "".join(f'    <Compile Include="{f}" />\n' for f in files)
    items += "".join(f'    <ProjectReference Include="{r}" />\n' for r in refs)
    return (f'<Project {MSB}>\n  <PropertyGroup><AssemblyName>{assembly}</AssemblyName><TargetFrameworkVersion>v4.8</TargetFrameworkVersion></PropertyGroup>\n'
            f'  <ItemGroup>\n{items}  </ItemGroup>\n</Project>\n')


SLN = """Microsoft Visual Studio Solution File, Format Version 12.00
Project("{FAE04EC0-301F-11D3-BF4B-00C04F79EFBC}") = "Orders", "src\\Orders\\Orders.csproj", "{11111111-1111-1111-1111-111111111111}"
EndProject
Project("{FAE04EC0-301F-11D3-BF4B-00C04F79EFBC}") = "Web", "src\\Web\\Web.csproj", "{22222222-2222-2222-2222-222222222222}"
EndProject
Project("{FAE04EC0-301F-11D3-BF4B-00C04F79EFBC}") = "Billing", "src\\Billing\\Billing.csproj", "{33333333-3333-3333-3333-333333333333}"
EndProject
Project("{00D1A9C2-B5F0-4AF3-8072-F6C62B433612}") = "Shop", "db\\Shop.sqlproj", "{44444444-4444-4444-4444-444444444444}"
EndProject
"""

ORDERS_CS = """using IBatisNet.DataMapper;

namespace Shop.Orders
{
    public class Order
    {
        public int Id;
        public decimal Total;
    }

    public static class OrderRepository
    {
        private static ISqlMapper mapper;

        public static void Save(Order order)
        {
            mapper.Update("Orders.SaveOrder", order);
        }

        public static Order Get(int id)
        {
            return (Order)mapper.QueryForObject("Orders.GetOrder", id);
        }

        public static Order Get(int id, bool archived)
        {
            return Get(id);
        }

        public static void Archive(int id)
        {
            mapper.Update("Orders.ArchiveOrder", id);
        }
    }

    public static class OrderService
    {
        public static void Place(Order order)
        {
            Validate(order);
            OrderRepository.Save(order);
        }

        public static Order Find(int id)
        {
            return OrderRepository.Get(id);
        }

        private static void Validate(Order order)
        {
        }
    }
}
"""

WEB_CS = """using Shop.Orders;

namespace Shop.Web
{
    public class OrderController
    {
        public void Post(Order order)
        {
            OrderService.Place(order);
        }

        public Order Show(int id)
        {
            return OrderService.Find(id);
        }
    }

    public class ReportJob
    {
        public void Run(int id)
        {
            OrderRepository.Archive(id);
        }
    }
}
"""

BILLING_CS = """namespace Shop.Billing
{
    public class InvoiceWriter
    {
        public void Write(int id)
        {
            Helper.Stamp(id);
        }
    }

    public static class Helper
    {
        public static void Stamp(int id) { }
    }
}
"""

# The iBATIS map and its configuration (read by the xml adapter; the link stage connects the C# call sites to the statements and the statements to SQL).
ORDERS_MAP = """<?xml version="1.0" encoding="utf-8" ?>
<sqlMap namespace="Orders" xmlns="http://ibatis.apache.org/mapping">
  <statements>
    <procedure id="SaveOrder" parameterClass="Order">dbo.usp_SaveOrder</procedure>
    <select id="GetOrder" parameterClass="int" resultClass="Order">select * from dbo.OrderSummary where OrderId = #value#</select>
    <update id="ArchiveOrder" parameterClass="int">update dbo.OrdersArchive set Archived = 1 where OrderId = #value#</update>
  </statements>
</sqlMap>
"""

SQLMAP_CONFIG = """<sqlMapConfig xmlns="http://ibatis.apache.org/dataMapper">
  <alias><typeAlias alias="Order" type="Shop.Orders.Order, Shop.Orders"/></alias>
  <sqlMaps><sqlMap resource="Maps/Orders.xml"/></sqlMaps>
</sqlMapConfig>
"""

VENDOR_SQL = "CREATE PROCEDURE dbo.usp_VendorSync AS\nBEGIN\n  UPDATE dbo.Orders SET Total = Total;\nEND\n"

FILES: dict[str, str] = {
    "Shop.sln": SLN,
    "src/Orders/Orders.csproj": _csproj("Shop.Orders", ["Orders.cs"]),
    "src/Orders/Orders.cs": ORDERS_CS,
    "src/Orders/Maps/Orders.xml": ORDERS_MAP,
    "src/Orders/SqlMap.config": SQLMAP_CONFIG,
    "src/Web/Web.csproj": _csproj("Shop.Web", ["Web.cs"], ["..\\Orders\\Orders.csproj"]),
    "src/Web/Web.cs": WEB_CS,
    "src/Billing/Billing.csproj": _csproj("Shop.Billing", ["Billing.cs"]),
    "src/Billing/Billing.cs": BILLING_CS,
    "third_party/VendorSync.sql": VENDOR_SQL,
}


def write_repo(root: Path) -> Path:
    """Write the SQL repository of tests/tsql_repo.py (db/..., other/...) plus the .NET projects, the iBATIS maps and a vendor file."""
    tsql_repo.write_repo(root, extra=FILES)
    return root
