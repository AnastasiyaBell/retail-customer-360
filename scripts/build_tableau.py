"""Build a local Tableau workbook from the pipeline's aggregate CSVs."""

import csv
import json
import uuid
from copy import deepcopy
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
from xml.etree import ElementTree as ET
from zipfile import ZIP_DEFLATED, ZipFile

from tableauhyperapi import (
    Connection,
    CreateMode,
    HyperProcess,
    Inserter,
    SqlType,
    TableDefinition,
    TableName,
    Telemetry,
)

ROOT = Path(__file__).resolve().parents[1]
PORTFOLIO = ROOT / "data/processed/portfolio"
VERSION = "18.1"  # Tableau 2025.2 workbook format
USER = "http://www.tableausoftware.com/xml/user"
ET.register_namespace("user", USER)
MONEY = 'n"$"#,##0.00;-"$"#,##0.00'
COUNT = "n#,##0"
PERCENT = "p0%"
TEAL = "#16766F"
INK = "#14323A"


def element(parent, tag, content=None, **attrs):
    child = ET.SubElement(
        parent, tag, {key.replace("_", "-"): str(value) for key, value in attrs.items()}
    )
    child.text = content
    return child


def identify(node):
    element(node, "simple-id", uuid="{" + str(uuid.uuid4()).upper() + "}")


def formatted(parent, message, size, color=INK, bold=False):
    element(
        element(parent, "formatted-text"),
        "run",
        message,
        fontsize=size,
        fontcolor=color,
        bold=str(bold).lower(),
    )


class Source:
    def __init__(self, book, stem, caption, fields):
        self.name = f"federated.{stem}"
        self.extract_name = f"Data/Extracts/{stem}.hyper"
        self.physical_fields = fields
        self.caption = caption
        self.fields = {}
        self.instances = {}
        path = PORTFOLIO / "bi_public" / f"{stem}.csv"
        with path.open(encoding="utf-8-sig", newline="") as stream:
            reader = csv.DictReader(stream)
            self.rows = list(reader)
            headers = reader.fieldnames or []
        if not self.rows or not fields.keys() <= set(headers):
            raise ValueError(f"Missing rows or required fields in {path}")
        self.node = element(
            book,
            "datasource",
            caption=caption,
            name=self.name,
            inline="true",
            version=VERSION,
        )
        connection = element(self.node, "connection", **{"class": "federated"})
        named = element(
            element(connection, "named-connections"),
            "named-connection",
            name=f"textscan.{stem}",
            caption=caption,
        )
        element(
            named,
            "connection",
            **{"class": "textscan"},
            filename=path.name,
            directory=path.parent.as_posix(),
            server="",
            password="",
        )
        relation = element(
            connection,
            "relation",
            name=path.name,
            type="table",
            table=f"[{stem}#csv]",
            connection=f"textscan.{stem}",
        )
        columns = element(
            relation,
            "columns",
            character_set="UTF-8",
            header="yes",
            locale="en_US",
            separator=",",
        )
        for key, (label, kind, aggregation, number_format) in fields.items():
            element(
                columns, "column", name=key, datatype=kind, ordinal=headers.index(key)
            )
            self.field(key, label, kind, aggregation, number_format)
        self.relation = relation
        self.object_id = f"{path.name}_{uuid.uuid4().hex.upper()}"
        element(
            self.node,
            "column",
            caption=path.name,
            datatype="table",
            name=f"[__tableau_internal_object_id__].[{self.object_id}]",
            role="measure",
            type="quantitative",
        )

    def write_extract(self, endpoint, path):
        types = {
            "integer": (int, SqlType.big_int(), 20),
            "real": (float, SqlType.double(), 5),
            "string": (str, SqlType.text(), 129),
        }
        table = TableDefinition(TableName("Extract", "Extract"))
        for key, (_, kind, _, _) in self.physical_fields.items():
            table.add_column(key, types[kind][1])
        converters = [
            (key, types[spec[1]][0]) for key, spec in self.physical_fields.items()
        ]
        with Connection(endpoint, path, CreateMode.CREATE_AND_REPLACE) as connection:
            connection.catalog.create_schema("Extract")
            connection.catalog.create_table(table)
            with Inserter(connection, table) as inserter:
                inserter.add_rows(
                    tuple(convert(row[key]) for key, convert in converters)
                    for row in self.rows
                )
                inserter.execute()

        # A Public workbook expects an enabled extract alongside its source connection.
        extract = element(
            self.node,
            "extract",
            count="-1",
            enabled="true",
            units="records",
            object_id="",
        )
        connection = element(
            extract,
            "connection",
            **{"class": "hyper"},
            dbname=self.extract_name,
            access_mode="readonly",
            default_settings="hyper",
            schema="Extract",
            tablename="Extract",
            username="tableau_internal_user",
        )
        extract_relation = element(
            connection,
            "relation",
            name="Extract",
            table="[Extract].[Extract]",
            type="table",
        )
        records = element(connection, "metadata-records")
        for index, (key, (_, kind, _, _)) in enumerate(self.physical_fields.items()):
            record = element(records, "metadata-record", **{"class": "column"})
            for tag, value in (
                ("remote-name", key),
                ("remote-type", types[kind][2]),
                ("local-name", f"[{key}]"),
                ("parent-name", "[Extract]"),
                ("remote-alias", key),
                ("ordinal", index),
                ("local-type", kind),
                ("aggregation", "Count" if kind == "string" else "Sum"),
                ("contains-null", "true"),
                ("object-id", f"[{self.object_id}]"),
            ):
                element(record, tag, str(value))
        graph = element(self.node, "object-graph")
        object_node = element(
            element(graph, "objects"),
            "object",
            caption=self.relation.get("name"),
            id=self.object_id,
        )
        element(object_node, "properties", context="").append(deepcopy(self.relation))
        element(object_node, "properties", context="extract").append(
            deepcopy(extract_relation)
        )

    def field(self, key, label, kind, aggregation, number_format="", formula=None):
        dimension = aggregation == "None"
        field_type = "nominal" if kind == "string" else "quantitative"
        column = element(
            self.node,
            "column",
            name=f"[{key}]",
            caption=label,
            datatype=kind,
            role="dimension" if dimension else "measure",
            type=field_type,
        )
        if number_format:
            column.set("default-format", number_format)
        if formula:
            element(column, "calculation", **{"class": "tableau"}, formula=formula)
        prefix = {"None": "none", "Sum": "sum", "User": "usr"}[aggregation]
        instance = ET.Element(
            "column-instance",
            {
                "column": f"[{key}]",
                "name": f"[{prefix}:{key}:{field_type[0]}k]",
                "derivation": aggregation,
                "pivot": "key",
                "type": field_type,
            },
        )
        self.fields[key] = column
        self.instances[key] = instance
        return key

    def discrete(self, key):
        self.instances[key].set("name", f"[none:{key}:ok]")
        self.instances[key].set("type", "ordinal")
        self.fields[key].set("type", "ordinal")

    def ref(self, key):
        return f"[{self.name}].{self.instances[key].get('name')}"

    def declare(self, view, keys):
        sources = element(view, "datasources")
        element(sources, "datasource", caption=self.caption, name=self.name)
        dependencies = element(view, "datasource-dependencies", datasource=self.name)
        for key in dict.fromkeys(keys):
            dependencies.extend(
                (deepcopy(self.fields[key]), deepcopy(self.instances[key]))
            )


def dimension(label, kind="string"):
    return label, kind, "None", ""


def measure(label, number_format=COUNT, kind="integer"):
    return label, kind, "Sum", number_format


def apply_filter(view, source, key, selected, group):
    if isinstance(selected, tuple):
        first, last = selected
        node = element(
            view,
            "filter",
            **{"class": "quantitative"},
            column=source.ref(key),
            filter_group=group,
            included_values="in-range",
        )
        element(node, "min", str(first))
        element(node, "max", str(last))
        return
    node = element(view, "filter", **{"class": "categorical"}, column=source.ref(key))
    level = source.instances[key].get("name")
    if group:
        node.set("filter-group", str(group))
    if selected is None:
        all_members = element(
            node, "groupfilter", function="level-members", level=level
        )
        all_members.set(f"{{{USER}}}ui-enumeration", "all")
        all_members.set(f"{{{USER}}}ui-marker", "enumerate")
    else:
        union = element(node, "groupfilter", function="union")
        union.set(f"{{{USER}}}ui-enumeration", "inclusive")
        union.set(f"{{{USER}}}ui-marker", "enumerate")
        union.set(f"{{{USER}}}ui-domain", "database")
        element(
            union,
            "groupfilter",
            function="member",
            level=level,
            member=json.dumps(selected),
        )


def worksheet(
    book, name, source, mark, *, rows=(), cols=(), label=None, filters=(), color=TEAL
):
    sheet = element(book, "worksheet", name=name)
    formatted(element(element(sheet, "layout-options"), "title"), name, 12, bold=True)
    table = element(sheet, "table")
    view = element(table, "view")
    source.declare(
        view,
        (*rows, *cols, *(key for key, _, _ in filters), *((label,) if label else ())),
    )
    for key, selected, group in filters:
        apply_filter(view, source, key, selected, group)
    if filters:
        slices = element(view, "slices")
        for key, _, _ in filters:
            element(slices, "column", source.ref(key))
    element(view, "aggregation", value="true")
    cell_style = element(element(table, "style"), "style-rule", element="cell")
    element(
        cell_style, "format", attr="font-size", value=23 if label and not rows else 11
    )
    pane = element(element(table, "panes"), "pane", id=0)
    element(element(pane, "view"), "breakdown", value="auto")
    element(pane, "mark", **{"class": mark})
    if label:
        element(element(pane, "encodings"), "text", column=source.ref(label))
    style = element(element(pane, "style"), "style-rule", element="mark")
    element(style, "format", attr="color", value=color)
    if label:
        for attr, value in (("mark-labels-show", "true"),):
            element(style, "format", attr=attr, value=value)
    for shelf, keys in (("rows", rows), ("cols", cols)):
        element(table, shelf, " / ".join(map(source.ref, keys)))
    identify(sheet)
    return name


def dashboard(book, windows, name, subtitle, note, views, filters=()):
    width, height = 1140, 750
    page = element(book, "dashboard", name=name)
    element(page, "style")
    element(
        page,
        "size",
        minwidth=width,
        maxwidth=width,
        minheight=height,
        maxheight=height,
        sizing_mode="fixed",
    )
    if filters:
        source = filters[0][1]
        source.declare(page, (key for _, _, key, _, _ in filters))
    zones = element(page, "zones")
    layout = element(
        zones, "zone", type_v2="layout-basic", id=1, x=0, y=0, w=100000, h=100000
    )

    def zone(bounds, **attrs):
        x, y, w, h = bounds
        return element(
            layout,
            "zone",
            id=len(layout) + 2,
            x=round(x / width * 100000),
            y=round(y / height * 100000),
            w=round(w / width * 100000),
            h=round(h / height * 100000),
            **attrs,
        )

    for message, bounds, size, color, bold in (
        (name, (18, 12, 1104, 37), 23, INK, True),
        (subtitle, (18, 52, 1104, 30), 11, TEAL, False),
        (note, (18, 688, 1104, 60), 10, INK, False),
    ):
        formatted(zone(bounds, type_v2="text"), message, size, color, bold)
    for sheet, bounds in views:
        style = element(zone(bounds, name=sheet), "zone-style")
        element(style, "format", attr="margin", value=7)
    for sheet, source, key, mode, bounds in filters:
        zone(
            bounds,
            name=sheet,
            type_v2="filter",
            param=source.ref(key),
            mode=mode,
            values="database",
        )
    identify(page)
    window = element(windows, "window", **{"class": "dashboard"}, name=name)
    viewpoints = element(window, "viewpoints")
    for sheet, _ in views:
        viewpoint = element(viewpoints, "viewpoint", name=sheet)
        element(
            viewpoint,
            "zoom",
            type="fit-width" if sheet.startswith("Category ") else "entire-view",
        )
    element(window, "active", id=1)
    identify(window)
    return window


def build():
    project = json.loads((ROOT / "config/project.json").read_text(encoding="utf-8"))
    crm = project["crm"]
    workbook = ET.Element(
        "workbook",
        {
            "version": VERSION,
            "original-version": VERSION,
            "source-platform": "win",
            "source-build": "2025.2.4 (20252.25.1003.1601)",
        },
    )
    manifest = element(workbook, "document-format-change-manifest")
    for feature in (
        "ObjectModelEncapsulateLegacy",
        "ObjectModelExtractV2",
        "ObjectModelTableType",
        "SchemaViewerObjectModel",
        "SheetIdentifierTracking",
        "WindowsPersistSimpleIdentifiers",
    ):
        element(manifest, feature)
    sources = element(workbook, "datasources")
    sheets = element(workbook, "worksheets")
    pages = element(workbook, "dashboards")
    windows = element(workbook, "windows")

    sales = Source(
        sources,
        "weekly_sales",
        "Weekly sales",
        {
            "source_week": dimension("Source week", "integer"),
            "segment": dimension("Latest RFM segment"),
            "sales_value": measure("Eligible sales (USD)", MONEY, "real"),
            "paid_baskets": measure("Paid baskets"),
        },
    )
    sales.field(
        "aov",
        "Average basket value (USD)",
        "real",
        "User",
        MONEY,
        "IF SUM([paid_baskets]) > 0 THEN SUM([sales_value]) / SUM([paid_baskets]) END",
    )
    snapshot = Source(
        sources,
        "segment_summary",
        "RFM snapshot",
        {
            "segment": dimension("Latest RFM segment"),
            "households": measure("Households"),
        },
    )
    categories = Source(
        sources,
        "category_sales",
        "Category sales and reach",
        {
            "category": dimension("Product category"),
            "segment": dimension("Category view segment"),
            "sales_value": measure("Eligible sales (USD)", MONEY, "real"),
            "category_purchasing_households": measure("Households buying the category"),
        },
    )
    risk = Source(
        sources,
        "risk_distribution",
        "Latest no-purchase risk",
        {
            "risk_band": dimension("Predicted no-purchase probability"),
            "households": measure("Scored households"),
        },
    )
    scenarios = Source(
        sources,
        "crm_scenarios",
        "CRM scenario alternatives",
        {
            "scenario_id": dimension("Selected scenario"),
            "gross_margin": dimension("Gross margin", "real"),
            "assumed_absolute_uplift": dimension("Assumed absolute uplift", "real"),
            "selected_households": measure("Contacts"),
            "worst_case_cost_usd": measure(
                "Maximum budget reserve (USD)", MONEY, "real"
            ),
            "scenario_incremental_profit_usd": measure(
                "Scenario contribution (USD)", MONEY, "real"
            ),
        },
    )
    for key in ("gross_margin", "assumed_absolute_uplift"):
        scenarios.discrete(key)
        scenarios.fields[key].set("default-format", PERCENT)
    targets = Source(
        sources,
        "crm_selected_segments",
        "Default CRM target segments",
        {
            "segment": dimension("Latest RFM segment"),
            "selected_households": measure("Contacts in the configured default"),
        },
    )

    snapshot_day = int(snapshot.rows[0]["snapshot_day"])
    audit = json.loads((ROOT / "reports/data_quality.json").read_text(encoding="utf-8"))
    coverage = audit["checks"]["transaction_overview"]
    period = f"Source days {coverage['first_day']}–{coverage['last_day']}"
    eligibility = (
        "Eligible lines have positive quantity and sales. A paid basket has at least"
        " one eligible line."
    )
    rfm = (
        f"RFM snapshot at day {snapshot_day} using {project['lookback_days']} source"
        " days"
    )
    weeks = [int(row["source_week"]) for row in sales.rows]
    purchase_filters = (
        ("source_week", (min(weeks), max(weeks)), 11),
        ("segment", None, 2),
    )
    cards = [
        worksheet(sheets, title, sales, "Text", label=key, filters=purchase_filters)
        for title, key in (
            ("Eligible sales (USD)", "sales_value"),
            ("Paid baskets", "paid_baskets"),
            ("Average basket value (USD)", "aov"),
        )
    ]
    weekly = [
        worksheet(
            sheets,
            title,
            sales,
            "Line",
            rows=(key,),
            cols=("source_week",),
            filters=purchase_filters,
            color=color,
        )
        for title, key, color in (
            ("Weekly eligible sales", "sales_value", TEAL),
            ("Weekly paid baskets", "paid_baskets", "#3468A2"),
        )
    ]
    first = dashboard(
        pages,
        windows,
        "Purchase overview",
        f"{period}  |  Weekly purchases grouped by latest RFM membership",
        f"{period}. {eligibility}\nAOV uses eligible sales divided by paid baskets."
        " Week and segment filters apply to this page.",
        [
            *((name, (18 + i * 292, 92, 286, 96)) for i, name in enumerate(cards)),
            (weekly[0], (18, 200, 870, 233)),
            (weekly[1], (18, 444, 870, 231)),
        ],
        [
            (weekly[0], sales, "source_week", "slider", (900, 104, 220, 82)),
            (weekly[0], sales, "segment", "checkdropdown", (900, 203, 220, 82)),
        ],
    )
    first.set("maximized", "true")

    category_filters = (("category", None, 3), ("segment", None, 4))
    total = worksheet(
        sheets, "Snapshot households", snapshot, "Text", label="households"
    )
    rfm_view = worksheet(
        sheets,
        "Households by RFM segment",
        snapshot,
        "Bar",
        rows=("segment",),
        cols=("households",),
    )
    risk_view = worksheet(
        sheets,
        f"Predicted {project['horizon_days']}-day no-purchase risk",
        risk,
        "Bar",
        rows=("risk_band",),
        cols=("households",),
        color="#3468A2",
    )
    category_views = [
        worksheet(
            sheets,
            title,
            categories,
            "Bar",
            rows=("category",),
            cols=(key,),
            filters=category_filters,
            color=color,
        )
        for title, key, color in (
            ("Category sales", "sales_value", TEAL),
            ("Category household reach", "category_purchasing_households", "#3468A2"),
        )
    ]
    dashboard(
        pages,
        windows,
        "Households and categories",
        f"{rfm}  |  Categories cover the full source window",
        f"{period}. {rfm}. {eligibility}\nCategory reach overlaps across categories."
        " Risk covers scored households and measures likelihood of no purchase.",
        [
            (total, (18, 90, 240, 90)),
            (rfm_view, (18, 181, 325, 225)),
            (risk_view, (18, 420, 325, 247)),
            (category_views[0], (353, 179, 383, 492)),
            (category_views[1], (738, 179, 384, 492)),
        ],
        [
            (
                category_views[0],
                categories,
                "category",
                "checkdropdown",
                (360, 93, 350, 78),
            ),
            (
                category_views[0],
                categories,
                "segment",
                "checkdropdown",
                (744, 93, 350, 78),
            ),
        ],
    )

    defaults = [
        row
        for row in scenarios.rows
        if float(row["gross_margin"]) == crm["gross_margin"]
        and float(row["assumed_absolute_uplift"]) == crm["assumed_absolute_uplift"]
    ]
    if len(defaults) != 1 or len({row["scenario_id"] for row in scenarios.rows}) != len(
        scenarios.rows
    ):
        raise ValueError(
            "Expected unique CRM scenarios and exactly one configured default."
        )
    if any(
        float(row["worst_case_cost_usd"]) > float(row["budget_usd"])
        or float(row["budget_usd"]) != crm["budget_usd"]
        for row in scenarios.rows
    ):
        raise ValueError(
            "CRM scenario reserve or exported budget conflicts with the configured"
            " budget."
        )
    default = defaults[0]["scenario_id"]
    crm_cards = []
    for title, key, number_format in (
        ("Contacts", "selected_households", COUNT),
        ("Maximum budget reserve (USD)", "worst_case_cost_usd", MONEY),
        ("Scenario contribution (USD)", "scenario_incremental_profit_usd", MONEY),
    ):
        guarded = scenarios.field(
            f"card_{key}",
            title,
            "real",
            "User",
            number_format,
            f"IF COUNTD([scenario_id]) = 1 THEN SUM([{key}]) END",
        )
        crm_cards.append(
            worksheet(
                sheets,
                title,
                scenarios,
                "Text",
                label=guarded,
                filters=(("scenario_id", default, 5),),
            )
        )
    sensitivity = worksheet(
        sheets,
        "Contribution by margin and assumed uplift (USD)",
        scenarios,
        "Text",
        rows=("gross_margin",),
        cols=("assumed_absolute_uplift",),
        label="scenario_incremental_profit_usd",
    )
    breakdown = worksheet(
        sheets,
        f"Default targets only ({default})",
        targets,
        "Bar",
        rows=("segment",),
        cols=("selected_households",),
    )
    dashboard(
        pages,
        windows,
        "Hypothetical CRM offer",
        f"USD {crm['discount_usd']:g} offer  |  USD {crm['budget_usd']:g} hard budget "
        f" |  USD {crm['contact_cost_usd']:.2f} per contact",
        f"{period}. {rfm}. {eligibility}\n{project['horizon_days']}-day scenario."
        " Contribution depends on margin and assumed uplift. Baseline risk reflects"
        " historical promotion conditions.",
        [
            *((name, (18 + i * 292, 91, 286, 104)) for i, name in enumerate(crm_cards)),
            (sensitivity, (18, 225, 654, 415)),
            (breakdown, (681, 225, 441, 415)),
        ],
        [(crm_cards[0], scenarios, "scenario_id", "dropdown", (902, 104, 219, 82))],
    )
    # Dashboard windows open at the first page. Worksheets remain editable in Tableau.
    for sheet in sheets:
        window = element(
            windows, "window", **{"class": "worksheet"}, name=sheet.get("name")
        )
        element(window, "cards")
        identify(window)

    path = PORTFOLIO / "tableau" / "Retail Customer 360.twbx"
    path.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=path.parent) as temp:
        temp = Path(temp)
        staged = temp / path.name
        with HyperProcess(
            Telemetry.DO_NOT_SEND_USAGE_DATA_TO_TABLEAU,
            parameters={"log_dir": str(temp)},
        ) as hyper:
            with ZipFile(staged, "w", ZIP_DEFLATED) as package:
                for source in (sales, snapshot, categories, risk, scenarios, targets):
                    extract = temp / Path(source.extract_name).name
                    source.write_extract(hyper.endpoint, extract)
                    package.write(extract, source.extract_name)
                ET.indent(workbook)
                package.writestr(
                    path.with_suffix(".twb").name,
                    ET.tostring(workbook, encoding="utf-8", xml_declaration=True),
                )
        # Stage beside the final workbook so it inherits the output folder's ACL.
        with NamedTemporaryFile(dir=path.parent, delete=False) as output:
            output.write(staged.read_bytes())
        pending = Path(output.name)
        try:
            pending.replace(path)
        finally:
            pending.unlink(missing_ok=True)
    return path


if __name__ == "__main__":
    print(build())
