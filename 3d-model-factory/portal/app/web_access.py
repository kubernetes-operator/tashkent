"""기존 인증이 없는 SQLAlchemy 앱용 부가 웹 계정/세션 저장소.

업무 테이블과 별개이며, 최초 관리자는 canggu 확인 뒤 원자적으로 등록한다.
"""
import hashlib
import json
import secrets
import time
from pathlib import Path
from threading import Lock
from urllib.parse import urlsplit
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel, Field
from sqlalchemy import MetaData, Table, Column, String, Integer, Text, select, insert, update, delete, func
from sqlalchemy.exc import IntegrityError
from starlette.concurrency import run_in_threadpool
import page_policy
import bootstrap

metadata=MetaData()
users=Table('ws_ui_users',metadata,Column('username',String(128),primary_key=True),Column('salt',String(64),nullable=False),Column('password_hash',String(128),nullable=False),Column('role',String(16),nullable=False),Column('pages',Text,nullable=False))
sessions=Table('ws_ui_sessions',metadata,Column('token_hash',String(64),primary_key=True),Column('username',String(128),nullable=False,index=True),Column('expires',Integer,nullable=False))
initialized=Table('ws_ui_initialized',metadata,Column('id',Integer,primary_key=True))
ITERATIONS=390000

class LoginBody(BaseModel):
    username:str=Field(min_length=1,max_length=128)
    password:str=Field(min_length=1,max_length=1024)
class BootstrapBody(LoginBody):
    confirm_password:str=Field(min_length=1,max_length=1024)
    canggu_username:str=Field(min_length=1,max_length=128)
    canggu_password:str=Field(min_length=1,max_length=4096)
class CreateBody(LoginBody):
    role:str='viewer'
    pages:list[str]=Field(default_factory=list)
class UpdateBody(BaseModel):
    role:str|None=None
    pages:list[str]|None=None
    password:str|None=Field(default=None,max_length=1024)
class PasswordBody(BaseModel):
    current_password:str=Field(min_length=1,max_length=1024)
    new_password:str=Field(min_length=8,max_length=1024)
    confirm_password:str=Field(min_length=8,max_length=1024)

def digest(password,salt):
    return hashlib.pbkdf2_hmac('sha256',password.encode(),bytes.fromhex(salt),ITERATIONS).hex()
def token_hash(token):return hashlib.sha256(token.encode()).hexdigest()
def validate_password(password):
    if not isinstance(password,str) or not 8<=len(password)<=1024:raise HTTPException(400,'비밀번호는 8~1024자로 입력하세요')
def validate(project,username,role,pages):
    try:return page_policy.normalize_username(username),page_policy.normalize(project,role,pages)
    except ValueError as error:raise HTTPException(400,str(error)) from error

def public(row):
    try:
        role=row['role'];pages=json.loads(row['pages'])
        if role not in ('admin','viewer') or not isinstance(pages,list):raise ValueError()
        return {'username':row['username'],'role':role,'pages':pages}
    except (KeyError,TypeError,ValueError):raise HTTPException(403,'계정 권한을 확인할 수 없습니다') from None

class Store:
    def __init__(self,engine,project,verifier=bootstrap.verify_admin):
        self.engine=engine;self.project=project;self.verifier=verifier
    def initialize(self):metadata.create_all(self.engine)
    def requires_bootstrap(self):
        with self.engine.connect() as conn:
            return not conn.execute(select(initialized.c.id)).first() and not conn.execute(select(users.c.username)).first()
    def register(self,body):
        if not self.requires_bootstrap():raise HTTPException(409,'최초 관리자 등록이 이미 완료되었습니다')
        if body.password!=body.confirm_password:raise HTTPException(400,'새 비밀번호가 일치하지 않습니다')
        validate_password(body.password)
        username,pages=validate(self.project,body.username,'admin',[])
        try:self.verifier(body.canggu_username,body.canggu_password)
        except bootstrap.BootstrapDenied:raise HTTPException(403,'canggu 관리자 인증이 필요합니다') from None
        except bootstrap.BootstrapUnavailable:raise HTTPException(503,'canggu 관리자 확인을 완료하지 못했습니다. 다시 시도하세요.') from None
        salt=secrets.token_hex(16);hashed=digest(body.password,salt)
        try:
            with self.engine.begin() as conn:
                # 단일 PK가 복수 프로세스/동시 최초 가입을 한 번만 허용한다.
                conn.execute(insert(initialized).values(id=1))
                conn.execute(insert(users).values(username=username,salt=salt,password_hash=hashed,role='admin',pages=json.dumps(pages)))
        except IntegrityError:raise HTTPException(409,'최초 관리자 등록이 이미 완료되었습니다') from None
        return {'ok':True}
    def login(self,username,password):
        with self.engine.connect() as conn:row=conn.execute(select(users).where(users.c.username==username)).mappings().first()
        valid=secrets.compare_digest(digest(password,row['salt'] if row else '00'*16),row['password_hash'] if row else '00'*32)
        if not row or not valid:raise HTTPException(401,'아이디 또는 비밀번호가 올바르지 않습니다')
        token=secrets.token_urlsafe(32)
        with self.engine.begin() as conn:
            # 비밀번호 확인 이후 변경된 계정에 새 세션을 남기지 않는다.
            # 비밀번호 변경/관리자 초기화와 같은 순서의 잠금으로 직렬화한다.
            conn.execute(update(initialized).where(initialized.c.id==1).values(id=1))
            current=conn.execute(select(users.c.password_hash).where(users.c.username==username)).scalar_one_or_none()
            if current is None or not secrets.compare_digest(current,row['password_hash']):raise HTTPException(401,'아이디 또는 비밀번호가 올바르지 않습니다')
            conn.execute(delete(sessions).where(sessions.c.expires<int(time.time())))
            conn.execute(insert(sessions).values(token_hash=token_hash(token),username=username,expires=int(time.time())+7*86400))
        return token
    def principal(self,token):
        if not token or len(token)>256:raise HTTPException(401,'로그인이 필요합니다')
        with self.engine.connect() as conn:
            row=conn.execute(select(users).join(sessions,users.c.username==sessions.c.username).where(sessions.c.token_hash==token_hash(token),sessions.c.expires>int(time.time()))).mappings().first()
        if not row:raise HTTPException(401,'로그인이 필요합니다')
        value=public(row)
        try:page_policy.normalize(self.project,value['role'],value['pages'])
        except ValueError:raise HTTPException(403,'계정 권한을 확인할 수 없습니다') from None
        return value
    def summary(self,principal):
        return {**principal,'pages':page_policy.effective(self.project,principal['role'],principal['pages']),'availablePages':page_policy.PAGES[self.project],'canManageUsers':principal['role']=='admin','passwordMinLength':8}
    def list_users(self):
        with self.engine.connect() as conn:return [public(r) for r in conn.execute(select(users).order_by(users.c.username)).mappings()]
    def create(self,body):
        validate_password(body.password);username,pages=validate(self.project,body.username,body.role,body.pages)
        salt=secrets.token_hex(16)
        try:
            with self.engine.begin() as conn:conn.execute(insert(users).values(username=username,salt=salt,password_hash=digest(body.password,salt),role=body.role,pages=json.dumps(pages)))
        except IntegrityError:raise HTTPException(409,'이미 존재하는 사용자입니다') from None
        return {'ok':True}
    def edit(self,username,changes):
        with self.engine.begin() as conn:
            # SQLite도 UPDATE로 쓰기 잠금을 먼저 얻는다. PostgreSQL에서는 단일 행 잠금이다.
            conn.execute(update(initialized).where(initialized.c.id==1).values(id=1))
            row=conn.execute(select(users).where(users.c.username==username)).mappings().first()
            if not row:raise HTTPException(404,'사용자가 없습니다')
            role=changes.get('role',row['role']);pages=changes.get('pages',json.loads(row['pages']))
            _,pages=validate(self.project,username,role,pages)
            if row['role']=='admin' and role!='admin' and conn.execute(select(func.count()).select_from(users).where(users.c.role=='admin')).scalar_one()<=1:raise HTTPException(409,'마지막 관리자는 강등할 수 없습니다')
            values={'role':role,'pages':json.dumps(pages)}
            if 'password' in changes:
                validate_password(changes['password']);salt=secrets.token_hex(16)
                values.update(salt=salt,password_hash=digest(changes['password'],salt))
                conn.execute(delete(sessions).where(sessions.c.username==username))
            conn.execute(update(users).where(users.c.username==username).values(**values))
        return {'ok':True}
    def change_password(self,principal,body):
        if body.new_password!=body.confirm_password:raise HTTPException(400,'새 비밀번호가 일치하지 않습니다')
        validate_password(body.new_password)
        with self.engine.begin() as conn:
            conn.execute(update(initialized).where(initialized.c.id==1).values(id=1))
            row=conn.execute(select(users).where(users.c.username==principal['username']).with_for_update()).mappings().first()
            if not row or not secrets.compare_digest(digest(body.current_password,row['salt']),row['password_hash']):raise HTTPException(403,'현재 비밀번호가 올바르지 않습니다')
            salt=secrets.token_hex(16)
            conn.execute(update(users).where(users.c.username==principal['username']).values(salt=salt,password_hash=digest(body.new_password,salt)))
            conn.execute(delete(sessions).where(sessions.c.username==principal['username']))
        return {'ok':True,'reauthenticate':True}
    def logout(self,token):
        with self.engine.begin() as conn:conn.execute(delete(sessions).where(sessions.c.token_hash==token_hash(token or '')))

class Limiter:
    def __init__(self):self.entries={};self.lock=Lock()
    def check(self,key):
        now=time.monotonic()
        with self.lock:
            self.entries={k:[t for t in ts if now-t<60] for k,ts in self.entries.items() if any(now-t<60 for t in ts)}
            attempts=self.entries.setdefault(key,[])
            if len(attempts)>=10:raise HTTPException(429,'잠시 후 다시 시도하세요')
            attempts.append(now)

def install(app,engine,project='tashkent',verifier=bootstrap.verify_admin):
    store=Store(engine,project,verifier);router=APIRouter(prefix='/api/auth');cookie='ws_'+project+'_session';limit=Limiter()
    def principal(request):return store.principal(request.cookies.get(cookie,''))
    def admin(request):
        p=principal(request)
        if p['role']!='admin':raise HTTPException(403,'관리자 권한이 필요합니다')
        return p
    @app.on_event('startup')
    def setup_accounts():store.initialize()
    @router.get('/status')
    def status():return {'bootstrapRequired':store.requires_bootstrap()}
    @router.post('/bootstrap')
    def register(body:BootstrapBody,request:Request):
        limit.check(request.client.host if request.client else 'unknown')
        return store.register(body)
    @router.post('/login')
    def login(body:LoginBody,request:Request):
        limit.check(request.client.host if request.client else 'unknown')
        token=store.login(body.username,body.password)
        access=store.summary(store.principal(token))
        targets={'products':'/','new':'/products/new','presets':'/presets','debug':'/debug','settings':'/settings'}
        target=next((url for page,url in targets.items() if page in access['pages']),'/settings')
        response=JSONResponse({'ok':True,'next':target})
        response.set_cookie(cookie,token,httponly=True,samesite='strict',secure=request.url.scheme=='https' or request.headers.get('x-forwarded-proto')=='https',max_age=7*86400,path='/')
        return response
    @router.post('/logout')
    def logout(request:Request):
        store.logout(request.cookies.get(cookie,''));response=JSONResponse({'ok':True});response.delete_cookie(cookie,path='/');return response
    @router.get('/ui/session')
    def ui_session(request:Request):return store.summary(principal(request))
    @router.post('/ui/password')
    def password(body:PasswordBody,request:Request):return store.change_password(principal(request),body)
    @router.get('/users')
    def list_users(request:Request):admin(request);return store.list_users()
    @router.post('/users')
    def create(body:CreateBody,request:Request):admin(request);return store.create(body)
    @router.patch('/users/{username}')
    def edit(username:str,body:UpdateBody,request:Request):
        admin(request);changes=body.model_dump(exclude_unset=True)
        if any(v is None for v in changes.values()):raise HTTPException(400,'변경 값은 null일 수 없습니다')
        return store.edit(username,changes)
    app.include_router(router)
    @app.get('/login',response_class=HTMLResponse)
    def login_page():
        return HTMLResponse(Path(__file__).with_name('web_login.html').read_text().replace('__PROJECT__',project).replace('__SERVICE__','모델 팩토리'))
    @app.middleware('http')
    async def protect(request,call_next):
        path=request.url.path
        if request.method not in ('GET','HEAD','OPTIONS'):
            origin=request.headers.get('origin')
            if origin and urlsplit(origin).netloc!=request.url.netloc:return JSONResponse({'detail':'요청 출처가 올바르지 않습니다'},status_code=403)
        public_route=path in ('/healthz','/login','/api/auth/login','/api/auth/bootstrap','/api/auth/status') or path.startswith('/static/')
        if not public_route:
            try:
                p=await run_in_threadpool(principal,request)
                if not path.startswith('/api/auth/'):
                    if path=='/settings':page='settings'
                    elif path=='/' or path.startswith('/products/') or path=='/products':page='new' if path in ('/products/new','/products') else 'products'
                    elif path.startswith('/presets') or path.startswith('/api/presets'):page='presets'
                    elif path in ('/debug','/dbcheck'):page='debug'
                    else:page='unknown'
                    if not page_policy.allowed(project,p['role'],p['pages'],page):raise HTTPException(403,'이 페이지에 접근할 권한이 없습니다')
                    if request.method not in ('GET','HEAD','OPTIONS') and p['role']!='admin':raise HTTPException(403,'관리자 권한이 필요합니다')
            except HTTPException as error:
                if error.status_code==401 and request.method=='GET' and not path.startswith('/api/') and 'text/html' in request.headers.get('accept',''):return RedirectResponse('/login',status_code=303)
                return JSONResponse({'detail':error.detail},status_code=error.status_code)
        response=await call_next(request)
        if not path.startswith('/static/'):
            response.headers['Cache-Control']='no-store';response.headers['Referrer-Policy']='same-origin'
        return response
    return store
