"""HB voice tools: robot-local HTTP task admission, never direct motor calls."""
import asyncio
import json
import fcntl
import time
from pathlib import Path
from urllib import request,error

PORT=5594
CHECK_LIMIT_S=60.
MARKER=Path('/etc/hb/local_approach_voice')
ACTIVE=Path('/run/hb-approach/active')


def enabled():return MARKER.is_file()


def claim_camera(path='/run/hb-approach/camera.lock'):
    file=open(path,'a')
    try:fcntl.flock(file,fcntl.LOCK_EX|fcntl.LOCK_NB)
    except BaseException:file.close();raise
    return file


def call(path,payload):
    data=json.dumps(payload,ensure_ascii=False).encode()
    req=request.Request('http://127.0.0.1:%d%s'%(PORT,path),data=data,headers={'Content-Type':'application/json'},method='POST')
    try:
        with request.urlopen(req,timeout=2) as response:return json.load(response)
    except error.HTTPError as exc:
        with exc:return json.load(exc)


async def outcome(reply):
    """Poll a checking task until it is really accepted or has ended; each poll is one short request."""
    task_id=reply['task_id'];end=time.monotonic()+CHECK_LIMIT_S
    while time.monotonic()<end:
        state=await asyncio.to_thread(call,'/status',{})
        if state.get('task_id')!=task_id:break
        if state.get('accepted'):
            return dict(reply,status='accepted',answer='Được rồi, mình đi tới đó nhé.' if reply.get('mode')=='execute' else reply.get('answer'))
        if not state.get('active'):
            return {'status':'not_accepted','state':state.get('state'),'task_id':task_id,'answer':state.get('answer') or 'Mình chưa đi tới đó được.'}
        await asyncio.sleep(.2)
    await asyncio.to_thread(call,'/cancel',{'task_id':task_id})
    return {'status':'not_accepted','task_id':task_id,'answer':'Mình chưa kiểm tra xong nên chưa đi, bạn thử lại giúp mình nhé.'}


async def start(params):
    task_id=None
    submitted=asyncio.ensure_future(asyncio.to_thread(call,'/approach',{'query':params.arguments.get('query','')}))
    try:
        result=await asyncio.shield(submitted)
        if result.get('status')=='checking':task_id=result.get('task_id');result=await outcome(result)
    except asyncio.CancelledError:   # nobody was told yes: do not leave the check running
        try:
            task_id=task_id or (await submitted).get('task_id')
            if task_id:await asyncio.to_thread(call,'/cancel',{'task_id':task_id})
        except Exception:pass
        raise
    except Exception:
        if task_id:
            try:await asyncio.to_thread(call,'/cancel',{'task_id':task_id})
            except Exception:pass
        result={'status':'unavailable','answer':'Chức năng đi tới vật chưa sẵn sàng.'}
    await params.result_callback(result)


async def cancel(params):
    try:result=await asyncio.to_thread(call,'/cancel',{})
    except Exception:result={'status':'unavailable','answer':'Mình gặp xíu vấn đề, chưa chắc đã dừng hẳn, bạn nói dừng lần nữa giúp mình nhé.'}
    await params.result_callback(result)


async def progress(params):
    try:result=await asyncio.to_thread(call,'/status',{})
    except Exception:result={'status':'unavailable','answer':'Chưa đọc được trạng thái tác vụ.'}
    await params.result_callback(result)


def tools():
    from pipecat.adapters.schemas.function_schema import FunctionSchema
    return [FunctionSchema(name='approach_object',description='Khi người dùng yêu cầu đi tới hoặc tiến lại gần một vật, gọi với mô tả vật. Chỉ báo tác vụ đã nhận nếu accepted; not_accepted là chưa đi, nói theo answer; không nói đã tới vật. Nếu busy không xếp hàng hoặc tự thử lại; nếu shadow chỉ nói đang quan sát, chưa đi. Không gọi đồng thời find_and_point/inspect_camera cho cùng task.',properties={'query':{'type':'string','description':'Một vật đích, ví dụ bình cứu hỏa.'}},required=['query'],handler=start),
            FunctionSchema(name='cancel_approach',description='Khi người dùng nói dừng đi hoặc hủy tiếp cận, gọi ngay. Đây không thay thế E-stop.',properties={},required=[],handler=cancel),
            FunctionSchema(name='approach_status',description='Đọc trạng thái tác vụ tiếp cận. Chỉ nói đã tới khi kết quả thực xác nhận; không suy diễn từ accepted hoặc ACK.',properties={},required=[],handler=progress)]
