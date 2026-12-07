import urllib.request, urllib.parse, http.cookiejar
B="https://www.heungkuklife.co.kr"; UA={"User-Agent":"Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/137 Safari/537.36"}
ref=B+"/front/public/saleProduct.do?searchFlgSale=N&beforeYn=N"
op=urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
p=op.open(urllib.request.Request(ref,headers=UA),timeout=60).read()
print("목록쪽:", len(p))
form={"searchFlgSale":"N","searchCdPublicPrtType1":"","searchCdPublicPrtType2":"","searchCdPublicPrtType3":"","beforeYn":"N","encValue":'Ej/K91qjDbXImA0MmaeivXeFO3Pk6gYajNFcYbw/oybkMjN6p1if2CFkDy+wU4M+ZrYJzZkvAGvuk9e2Wu6snEt2gWhuJwH59WMPbzTkYDPCj2tmsv6Am1hnUO2aWkLeOr4QNs7oEnSQqg0uXTM1Un/8cqwb5w+Flnq5AoInrDkA=AAQA',"searchText":""}
r=op.open(urllib.request.Request(B+"/servlet/DownLoadEnc.do",data=urllib.parse.urlencode(form).encode(),headers={**UA,"Referer":ref,"Content-Type":"application/x-www-form-urlencoded"}),timeout=180)
d=r.read(); print("결과:", r.status, r.headers.get("Content-Disposition"), len(d))
print("본문:", " ".join(d[:1500].decode("utf-8","ignore").split()))
