"""One or two perception workers of one search, started and warmed before the first view (S4c).

A worker only turns an already captured view into bbox and target files with view_core, in this P4 run's interpreter. It has
no camera, motor or agent access and calls no provider until it is handed a view. It never outlives the P4 process.
"""
import json
import multiprocessing
import os
from pathlib import Path
import signal
import sys
import threading
import time
import traceback

HERE=Path(__file__).resolve().parent
APP=HERE.parents[2]
TARGET=APP/'experiments/r1_target_control'


class PoolNotReady(Exception):
    """No view was handed to any worker: the caller may still use the pipeline subprocess."""


def settings_from_args(args):
    """The configs PipelineBackend would pass to pipeline.py, with that command's defaults."""
    def option(flag,default):
        return str(args[args.index(flag)+1]) if flag in args else str(default)
    return {'args':list(args),
            'vision_config':option('--vision-config',TARGET/'vision_config.json'),
            'bbox_config':option('--bbox-config',APP/'experiments/r1_object_grounding/p2_bbox_baseline/config.json'),
            'runtime_root':option('--runtime-root',APP/'third_party/Happy-Baby-R1-develop')}


def _exit_with_parent():
    multiprocessing.parent_process().join()
    os._exit(1)


def worker_main(connection,settings):
    signal.signal(signal.SIGINT,signal.SIG_IGN)  # P4 decides when a worker stops
    threading.Thread(target=_exit_with_parent,daemon=True).start()
    sys.path[:0]=[str(TARGET),str(APP)]
    import cv2,numpy
    from PIL import Image,ImageDraw
    import view_core
    view_core.bbox_module()
    view_core.load_setup(TARGET/'config.json',Path(settings['vision_config']),Path(settings['runtime_root']))
    connection.send({'v':1,'op':'ready','pid':os.getpid(),'ready_ns':time.monotonic_ns()})
    while True:
        try:request=connection.recv()
        except EOFError:return
        connection.send(process_request(view_core,settings,request))


def process_request(view_core,settings,request):
    reply={'v':1,'op':'view_result','task_id':request.get('task_id'),'view_id':request.get('view_id'),'ok':False,
           'output_dir':request.get('output_dir'),'capture_sha256':request.get('capture_sha256'),
           'started_ns':time.monotonic_ns(),'error_code':None,'log':''}
    try:
        if request.get('v')!=1 or request.get('op')!='process_view':reply['error_code']='protocol_error'
        elif time.monotonic_ns()>=request['deadline_ns']:reply['error_code']='expired'
        elif (json.loads((Path(request['capture_dir'])/'capture.json').read_text())['image_sha256']
              !=request['capture_sha256']):reply['error_code']='capture_changed'
        else:
            argv=[str(TARGET/'pipeline.py'),'--capture-dir',request['capture_dir'],'--query',request['query'],
                  '--output-dir',request['output_dir'],*settings['args'],'--inline-bbox']
            result=view_core.run_captured_view(capture_dir=request['capture_dir'],query=request['query'],
                output_dir=request['output_dir'],bbox_config=settings['bbox_config'],
                vision_config=settings['vision_config'],runtime_root=settings['runtime_root'],argv=argv)
            reply.update(ok=True,log=json.dumps(result,ensure_ascii=False,indent=2)+'\n')
    except (Exception,KeyboardInterrupt,SystemExit):
        reply.update(error_code='pipeline_failed',log=traceback.format_exc())
    reply['finished_ns']=time.monotonic_ns()
    return reply


class _Worker:
    def __init__(self,process,connection):
        self.process=process;self.connection=connection;self.state='starting'


class ViewPool:
    """start() returns at once. process() is called from at most two threads; each worker holds one view at a time.
    A view handed to a worker is never handed out again, whatever happens to that worker."""
    def __init__(self,count,settings,ready_timeout_s=10,view_timeout_s=120,cancelled=lambda:False,target=worker_main):
        if count not in (1,2):raise ValueError('perception workers must be 1 or 2')
        self.count=count;self.settings=settings;self.target=target
        self.ready_timeout_s=ready_timeout_s;self.view_timeout_s=view_timeout_s;self.cancelled=cancelled
        self.workers=[];self.lock=threading.RLock();self.dispatched=0;self.ready=0;self.closed=False;self.aborted=False
        self.started=None
        self.stats={'workers':count,'ready_ms':[],'views':[],'not_ready':0}

    def start(self):
        self.started=time.monotonic()
        try:
            context=multiprocessing.get_context('spawn')
            for _ in range(self.count):
                ours,theirs=context.Pipe()
                process=context.Process(target=self.target,args=(theirs,self.settings),daemon=True)
                process.start();theirs.close()
                self.workers.append(_Worker(process,ours))
        except Exception:  # whatever did start still serves; with none, process() raises PoolNotReady
            traceback.print_exc()

    def _collect_ready(self):
        for worker in self.workers:
            if worker.state=='starting' and worker.connection.poll(0):
                try:message=worker.connection.recv()
                except (EOFError,OSError):message={}
                worker.state='idle' if message.get('op')=='ready' else 'dead'
                if worker.state=='idle':
                    self.ready+=1
                    self.stats['ready_ms'].append(round((message['ready_ns']/1e9-self.started)*1000,3))
            if worker.state in ('starting','idle') and not worker.process.is_alive():worker.state='dead'

    def _check_cancel(self):
        if self.aborted or self.cancelled():
            self.cancel();raise InterruptedError('cancelled')

    def _acquire(self):
        began=time.monotonic()
        while True:
            self._check_cancel()
            with self.lock:
                if self.closed:
                    if self.dispatched:raise RuntimeError('vision pipeline failed; inspect view log')
                    raise PoolNotReady('pool closed')
                self._collect_ready()
                for worker in self.workers:
                    if worker.state=='idle':
                        worker.state='busy';self.dispatched+=1
                        return worker
                if all(worker.state=='dead' for worker in self.workers):
                    if self.dispatched:raise RuntimeError('vision pipeline failed; inspect view log')
                    raise PoolNotReady('no perception worker')
                if not self.dispatched and not self.ready and time.monotonic()-self.started>=self.ready_timeout_s:
                    raise PoolNotReady('perception workers not ready')
                if time.monotonic()-began>self.view_timeout_s+self.ready_timeout_s:
                    raise TimeoutError('vision pipeline timeout')
            time.sleep(.01)

    def process(self,request):
        asked=time.monotonic()
        worker=self._acquire()
        sent=time.monotonic();deadline=sent+self.view_timeout_s
        try:
            worker.connection.send({**request,'deadline_ns':int(deadline*1e9)})
            while not worker.connection.poll(.01):
                self._check_cancel()
                if time.monotonic()>deadline:
                    self._reap(worker);raise TimeoutError('vision pipeline timeout')
                if not worker.process.is_alive() and not worker.connection.poll(0):raise EOFError
            reply=worker.connection.recv()
        except (EOFError,OSError) as exc:
            if isinstance(exc,(TimeoutError,InterruptedError)):raise
            self._reap(worker);self._check_cancel()
            raise RuntimeError('vision pipeline failed; inspect view log') from None
        if any(reply.get(k)!=request[k] for k in ('v','task_id','view_id','capture_sha256','output_dir')):
            self._reap(worker);raise RuntimeError('vision worker reply does not match its view')
        done=time.monotonic()
        work_ms=(reply['finished_ns']-reply['started_ns'])/1e6
        with self.lock:
            worker.state='idle'
            self.stats['views'].append({'view_id':request['view_id'],'ok':reply['ok'],
                'asked_ms':round((asked-self.started)*1000,3),'sent_ms':round((sent-self.started)*1000,3),
                'done_ms':round((done-self.started)*1000,3),'work_ms':round(work_ms,3),
                'overhead_ms':round((done-sent)*1000-work_ms,3)})
        return reply

    def _reap(self,worker):
        with self.lock:
            worker.state='dead'
            if worker.process.is_alive():worker.process.terminate()
            worker.process.join(2)
            if worker.process.is_alive():
                worker.process.kill();worker.process.join(2)

    def cancel(self):
        """Take no more views and reap every worker, mid-view or not."""
        self.aborted=True
        self.close()

    def close(self):
        with self.lock:
            if not self.closed:self._collect_ready()  # for the stats of a worker that was never needed
            self.closed=True
            for worker in self.workers:self._reap(worker)
