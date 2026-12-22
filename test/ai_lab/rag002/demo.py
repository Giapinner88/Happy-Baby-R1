"""Local text-only test. Never sends a query off this host."""
import argparse
from session import Session

def main():
    ap=argparse.ArgumentParser()
    ap.add_argument('--demo-event',action='store_true',help='Enable historical event fixture for 60 seconds')
    ap.add_argument('--model',action='store_true',help='Use an existing local Qwen llama-server on port 19873')
    ap.add_argument('questions',nargs='+')
    args=ap.parse_args()
    s=Session('local-demo')
    if args.demo_event:
        s.configure(demo_seconds=60)
    if args.model:
        import requests
        from bench import ask,clock
        client=requests.Session()
        client.trust_env=False
    for q in args.questions:
        req=s.begin(q,chat_only=True)
        result=s.local_faq(req)
        if result is None:
            payload=s.prepare(req)
            if args.model:
                raw=ask(client,payload,True,clock(),128)
                if raw.get('finish')!='stop':
                    s.cancel()
                    print('Chưa có câu trả lời trọn vẹn.')
                    continue
                result=s.finish(req,raw['reply'])
            elif req.hit.key:
                result=s.finish(req,'')
            else:
                s.cancel()
                result='Không truy xuất. Câu này cần đi theo luồng hội thoại hoặc công cụ riêng.'
        print(result)
if __name__=='__main__':
    main()
