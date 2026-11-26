import httpx
from datetime import datetime, timedelta

to_date = datetime.now()
from_date = to_date - timedelta(days=30)
fmt = "%Y%m%d"
url = f"https://api.bseindia.com/BseIndiaAPI/api/AnnSubCategoryGetData/w?pageno=1&strCat=Corp.+Action&subcategory=Bonus&strPrevDate={from_date.strftime(fmt)}&strToDate={to_date.strftime(fmt)}&strSearch=P&strType=C"

headers = {
    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64)',
    'Accept': 'application/json, text/plain, */*',
    'Referer': 'https://www.bseindia.com/',
}

print(f"URL: {url}")
with httpx.Client(http2=True, headers=headers, timeout=15.0) as client:
    res = client.get(url)
    print("Status:", res.status_code)
    try:
        data = res.json()
        table = data.get("Table", [])
        print(f"Found {len(table)} announcements in the last 30 days")
        if table:
            print("First item:", table[0].get("HEADLINE"))
    except Exception as e:
        print("Error parsing JSON:", e)
        print("Response text:", res.text[:500])
