import sys
from aiohttp import ClientSession,ClientTimeout,web
async def proxy(req):
 headers={}
 if req.content_type=='application/json' and req.method=='POST':
  data=await req.json()
  if 'messages' in data:
   owner=req.headers.get('X-Storm-Agent-ID')
   if not owner:raise web.HTTPBadRequest(reason='missing STORM owner')
   data['session_id']='cachetools-'+owner
  kwargs={'json':data}
 else:kwargs={'data':await req.read()}
 async with req.app['client'].request(req.method,'http://'+sys.argv[1]+':28714'+req.path_qs,**kwargs) as resp:
  result=web.StreamResponse(status=resp.status,headers={'Content-Type':resp.headers.get('Content-Type','application/octet-stream')});await result.prepare(req)
  async for block in resp.content.iter_any(): await result.write(block)
  return result
async def client(app):
 async with ClientSession(timeout=ClientTimeout(total=2000)) as sess:
  app['client']=sess;yield
app=web.Application(client_max_size=64<<20);app.cleanup_ctx.append(client);app.router.add_route('*','/{path:.*}',proxy)
web.run_app(app,host=sys.argv[1],port=28715)
