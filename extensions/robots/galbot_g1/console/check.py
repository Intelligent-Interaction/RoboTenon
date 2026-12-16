import json,urllib.request as u,urllib.error
url='http://192.168.1.88:8088'
def post(**d):
 try:res=u.urlopen(u.Request(url+'/action',json.dumps(d).encode(),{'Origin':url,'Content-Type':'application/json'}),timeout=3)
 except urllib.error.HTTPError as e:res=e
 return json.load(res)
import time
json.load(u.urlopen(url+'/state'))
time.sleep(.7)
for a in ['left_arm','right_arm']:
 for i in range(3):
  for n in [-1,1]:
   json.load(u.urlopen(url+'/state'))
   print(a,i,n,post(op='preview',kind='tool',group=a,axis=i,step=n))
