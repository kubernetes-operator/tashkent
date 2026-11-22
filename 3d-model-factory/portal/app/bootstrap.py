"""최초 관리자 등록을 위한 canggu 검증. 자격증명과 토큰은 저장하지 않는다.

동기 함수이므로 비동기 웹 서버에서는 threadpool에서 실행한다.
최초 등록의 원자적 단일 실행은 각 서비스의 저장소 트랜잭션에서 보장한다.
"""
import json
from urllib.error import HTTPError, URLError
from urllib.request import Request, HTTPRedirectHandler, ProxyHandler, build_opener

BASE = 'http://canggu-hub.canggu-system.svc.cluster.local:8000/api/auth'
MAX_RESPONSE = 65536

class BootstrapDenied(Exception):
    """인증 실패 또는 관리자 아님."""

class BootstrapUnavailable(Exception):
    """검증 서버 연결 실패. 인증을 우회하지 않는다."""

class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self,req,fp,code,msg,headers,newurl):
        return None

def _call(path,body=None,token=None):
    headers={'Accept':'application/json','Content-Type':'application/json'}
    if token:
        if not isinstance(token,str) or len(token)>8192 or any(ord(c)<33 or ord(c)>126 for c in token):
            raise BootstrapUnavailable('관리자 확인 응답이 올바르지 않습니다')
        headers['Authorization']='Bearer '+token
    request=Request(BASE+path,data=None if body is None else json.dumps(body).encode(),headers=headers,method='GET' if body is None else 'POST')
    try:
        with build_opener(ProxyHandler({}),_NoRedirect()).open(request,timeout=5) as response:
            data=response.read(MAX_RESPONSE+1)
            if len(data)>MAX_RESPONSE: raise ValueError('response too large')
            value=json.loads(data)
            if not isinstance(value,dict): raise ValueError('not an object')
            return value
    except HTTPError as error:
        error.close()
        if error.code in (401,403): raise BootstrapDenied('canggu 관리자 인증이 필요합니다') from None
        raise BootstrapUnavailable('canggu 관리자 확인에 실패했습니다') from None
    except (URLError,OSError,ValueError):
        raise BootstrapUnavailable('canggu 관리자 확인에 실패했습니다') from None

def verify_admin(username,password):
    if not isinstance(username,str) or not isinstance(password,str) or not username.strip() or not password or len(username)>128 or len(password)>4096:
        raise BootstrapDenied('canggu 관리자 인증이 필요합니다')
    login=_call('/login',{'username':username,'password':password})
    token=login.get('token')
    if not isinstance(token,str) or not token:
        raise BootstrapUnavailable('관리자 확인 응답이 올바르지 않습니다')
    # login 응답의 클라이언트/토큰 내 role을 신뢰하지 않고 현재 서버 상태를 확인한다.
    principal=_call('/me',token=token)
    actual=principal.get('username')
    if principal.get('role')!='admin' or not isinstance(actual,str) or not actual:
        raise BootstrapDenied('canggu 관리자 계정이 필요합니다')
    return actual
