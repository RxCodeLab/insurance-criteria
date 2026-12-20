SOURCES = {
    "law": "보건복지부 약제 고시",
    "mfds": "식약처 허가정보",
    "benefit": "보건복지부 보험급여",
    "hira": "심평원 항암요법·심사지침",
    "hira_products": "심평원 약가기준",
}
HIRA_COLLECTION_RECEIPT = "collection-receipt.json"
FEED_SOURCES = {
    "mohw_drug": "law",
    "mohw_benefit": "benefit",
    "hira_onc": "hira",
    "hira_guideline": "hira",
}
FEED_HISTORY_FILES = {
    "mohw_drug": ("versions.json", "raw"),
    "mohw_benefit": ("versions_benefit.json", "raw_benefit"),
}
