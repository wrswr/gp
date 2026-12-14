from data_store.public_news_adapter import _verified_cninfo_quarterly_metrics


def test_extracts_reported_quarter_and_ytd_changes_separately():
    # Table cells transcribed from CNINFO's issuer PDF for 600460 Q3 2026:
    # https://static.cninfo.com.cn/finalpage/2026-10-31/1225650191.PDF
    text = (
        "600460 一、主要财务数据 （一）主要会计数据和财务指标 单位：元 "
        "营业收入 3,675,892,980.61 8.85 10,937,820,557.85 12.61 "
        "归属于上市公司股东的净 利润 17,827,832.80 -78.84 "
        "533,752,486.28 52.91 经营活动产生的现金流量 净额 "
        "不适用 不适用 875,833,398.09 -26.93"
    )

    facts = _verified_cninfo_quarterly_metrics(
        "杭州士兰微电子股份有限公司2026年第三季度报告", text, "600460",
    )

    assert facts == {
        "quarter_revenue_yoy_pct": 8.85,
        "ytd_revenue_yoy_pct": 12.61,
        "quarter_net_profit_yoy_pct": -78.84,
        "ytd_net_profit_yoy_pct": 52.91,
        "ytd_operating_cashflow_yoy_pct": -26.93,
        "report_period": "2026-Q3",
        "basis": "official_cninfo_quarterly_report_pdf",
    }


def test_does_not_extract_without_quarterly_report_or_exact_issuer_code():
    text = "600460 营业收入 100 5 200 10"
    assert _verified_cninfo_quarterly_metrics("公司公告", text, "600460") == {}
    assert _verified_cninfo_quarterly_metrics("2026年第三季度报告", text, "600460") == {}
    assert _verified_cninfo_quarterly_metrics(
        "2026年第三季度报告", text.replace("600460", "000001"), "600460",
    ) == {}
