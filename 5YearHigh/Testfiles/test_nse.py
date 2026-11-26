import httpx

headers = {
    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/117.0.0.0 Safari/537.36',
    'Accept': 'application/json, text/plain, */*',
    'Accept-Language': 'en-US,en;q=0.9',
    'Referer': 'https://www.nseindia.com/',
}
client = httpx.Client(http2=True, headers=headers, timeout=15.0, follow_redirects=True)
res = client.get('https://www.nseindia.com/', timeout=5.0)
print("Homepage:", res.status_code)
res = client.get('https://www.nseindia.com/api/corporate-announcements?index=equities')
print("API:", res.status_code)
print(res.text[:500])
