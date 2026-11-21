"""Hub-only bounded import and selection of future Windows installation media.

No paths supplied by the peer are opened on the Host. Only framed byte streams
are accepted. No installation, native dispatch, disk write or reboot is exposed.
"""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path,PurePosixPath
import hashlib
import json
import os
import re
import shutil
import socket
import stat
import struct
import tarfile
import threading
import time
import uuid
import zipfile
from apx_portable_native import digest,guid
from apx_portable_native_io import STATE,atomic,trusted,locked,mounted,regular
from apx_portable_native_media import wim_xml

SOCKET=Path('/run/apx/native-source-v4/source.sock')
IMPORTS=STATE/'imports'
ACTIVITY=STATE/'source-activity.json'
INDEX=STATE/'source-imports.json'
MAX_HEADER=8192
MAX_ISO=20*1024**3
MAX_DRIVERS=4*1024**3
RESERVE=112*1024**3


def exact(conn,count):
    data=bytearray()
    while len(data)<count:
        chunk=conn.recv(min(count-len(data),1024**2))
        if not chunk:raise ValueError('A transferência foi interrompida.')
        data.extend(chunk)
    return bytes(data)


def receive(conn):
    size=struct.unpack('!I',exact(conn,4))[0]
    if not 0<size<=MAX_HEADER:raise ValueError('Pedido de ficheiros inválido.')
    value=json.loads(exact(conn,size))
    if type(value) is not dict:raise ValueError('Pedido inválido.')
    return value


def send(conn,value):
    payload=json.dumps(value,ensure_ascii=True).encode()
    if len(payload)>65536:raise ValueError('Resposta de ficheiros demasiado grande.')
    conn.sendall(struct.pack('!I',len(payload))+payload)


def request(value):
    operation=value.get('operation')
    fields={'status':{'operation'},'upload':{'operation','kind','name','size','sha256'},
            'configure':{'operation','iso_token','driver_token','image_index'}}
    if operation not in fields or set(value)!=fields[operation]:raise ValueError('Pedido de ficheiros desconhecido.')
    if operation=='upload':
        kind=value['kind'];name=value['name'];size=value['size'];sha=value['sha256']
        if kind not in {'iso','drivers'} or type(size) is not int or not 0<size<=(MAX_ISO if kind=='iso' else MAX_DRIVERS):
            raise ValueError('O ficheiro excede o tamanho permitido.')
        if kind=='iso' and size<1024**3:raise ValueError('Seleciona uma ISO Windows completa.')
        if type(name) is not str or not 1<=len(name)<=255 or any(ord(c)<32 for c in name) or '/' in name or '\\' in name:
            raise ValueError('Nome de ficheiro inválido.')
        if type(sha) is not str or (sha and not re.fullmatch('[a-f0-9]{64}',sha)) or (kind=='iso' and not sha):
            raise ValueError('Introduz o SHA-256 oficial da ISO, com 64 caracteres.')
    if operation=='configure':
        guid(value['iso_token'])
        if value['driver_token']:guid(value['driver_token'])
        if type(value['driver_token']) is not str or type(value['image_index']) is not int or not 1<=value['image_index']<=100:
            raise ValueError('Escolha de edição ou drivers inválida.')
    return operation


def activity(message,**values):
    atomic(ACTIVITY,dict(message=message,updated_at=int(time.time()),**values))


def assert_idle():
    if (STATE/'pending.json').exists():raise ValueError('Conclui a operação Windows atual antes de trocar os ficheiros.')


def metadata(token,kind):
    guid(token);value=trusted(IMPORTS/token/'metadata.json')
    if value.get('profile')!='apx-native-source-import-v4' or value.get('token')!=token or value.get('kind')!=kind:
        raise ValueError('A seleção de ficheiros mudou. Escolhe novamente.')
    return value


def public(value):
    return {key:value[key] for key in ['token','kind','name','sha256','size','editions'] if key in value}


def status():
    value={'available':True,'iso':None,'drivers':None,'source_ready':False,'image_index':None,'activity':{}}
    if INDEX.exists():
        index=trusted(INDEX)
        for kind in ['iso','drivers']:
            if index.get(kind):
                try:value[kind]=public(metadata(index[kind],kind))
                except (OSError,ValueError):pass
    if (STATE/'source.json').exists():
        source=trusted(STATE/'source.json')
        same_iso=bool(value['iso'] and source.get('iso_token')==value['iso']['token'])
        same_driver=source.get('driver_token','')==(value['drivers']['token'] if value['drivers'] else '')
        value['source_ready']=same_iso and same_driver
        if same_iso:
            value['image_index']=source['image_index'];value['selected_driver_token']=source.get('driver_token','')
            value['source_sha256']=digest(source)
    if ACTIVITY.exists():value['activity']=trusted(ACTIVITY)
    return value


def member_name(name):
    # Windows cannot address these names consistently. Normalize only path
    # separators; never rename signed driver files or trust archive links.
    if type(name) is not str or '\\' in name:raise ValueError('Caminho de drivers inválido.')
    while name.startswith('./'):name=name[2:]
    path=PurePosixPath(name)
    if path.is_absolute() or not path.parts or len(path.parts)>13 or any(p in {'.','..'} for p in name.split('/') if p) or len(name)>240:
        raise ValueError('O pacote de drivers contém um caminho inseguro.')
    for part in path.parts:
        if part.endswith((' ','.')) or any(ord(c)<32 or c in '<>:"|?*' for c in part) or re.fullmatch(r'(?:con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\..*)?',part,re.I):
            raise ValueError('O pacote contém um nome incompatível com Windows.')
    return path


def normalize_drivers(source,destination):
    """Repack regular files into a canonical tar; no extraction on the Host."""
    seen=set();directories=set();sizes=0;count=0;inf=False
    with tarfile.open(destination,'x') as out:
        def add(name,size,stream):
            nonlocal sizes,count,inf
            path=member_name(name);key=str(path).casefold()
            parents={str(p).casefold() for p in path.parents if str(p)!='.'}
            if key in seen or key in directories or parents&seen:raise ValueError('O pacote contém nomes de ficheiros repetidos ou incompatíveis.')
            directories.update(parents);seen.add(key);sizes+=size;count+=1
            if size<0 or sizes>MAX_DRIVERS or count>10000:raise ValueError('O pacote de drivers é demasiado grande.')
            info=tarfile.TarInfo(str(path));info.size=size;info.mode=0o644
            out.addfile(info,stream);inf|=path.suffix.lower()=='.inf'
        if zipfile.is_zipfile(source):
            with zipfile.ZipFile(source) as package:
                for item in package.infolist():
                    mode=(item.external_attr>>16)&0xffff
                    if stat.S_ISLNK(mode) or (stat.S_IFMT(mode) not in {0,stat.S_IFREG,stat.S_IFDIR}):raise ValueError('O pacote não pode conter ligações ou ficheiros especiais.')
                    member_name(item.filename.rstrip('/'))
                    if item.is_dir():continue
                    with package.open(item) as stream:add(item.filename,item.file_size,stream)
        else:
            with tarfile.open(source,'r:*') as package:
                for item in package:
                    if item.isdir() and item.name in {'.','./'}:continue
                    member_name(item.name.rstrip('/'))
                    if item.isdir():continue
                    if not item.isfile():raise ValueError('O pacote não pode conter ligações ou ficheiros especiais.')
                    with package.extractfile(item) as stream:add(item.name,item.size,stream)
    if not inf:raise ValueError('Escolhe drivers extraídos com ficheiros .inf; instaladores .exe não são aceites.')
    if destination.stat().st_size>MAX_DRIVERS:raise ValueError('O pacote normalizado excede o limite de drivers.')


def editions(iso):
    with mounted(iso,readonly=True,fstype='udf',options=['loop']) as root:
        image=root/'sources/install.wim'
        if not image.is_file():image=root/'sources/install.esd'
        if not image.is_file():raise ValueError('A ISO não contém uma imagem Windows instalável.')
        tree=wim_xml(image);result=[]
        for item in tree.findall('IMAGE'):
            if item.findtext('WINDOWS/ARCH')!='9':continue
            index=int(item.get('INDEX','0'));name=item.findtext('DISPLAYNAME') or item.findtext('NAME') or 'Windows'
            if not 1<=index<=100 or len(name)>160 or any(ord(c)<32 for c in name):raise ValueError('Edição Windows inválida.')
            result.append(dict(index=index,name=name))
        if not result or len(result)>100 or len({v['index'] for v in result})!=len(result):raise ValueError('Não foram encontradas edições Windows x64 válidas.')
        return result


def cleanup():
    if not IMPORTS.exists():return
    protected=set()
    if INDEX.exists():protected.update(v for v in trusted(INDEX).values() if type(v) is str)
    if (STATE/'source.json').exists():
        source=trusted(STATE/'source.json');protected.update(source.get(key,'') for key in ['iso_token','driver_token'])
    for path in IMPORTS.iterdir():
        if path.name not in protected and not path.is_symlink() and path.is_dir():
            guid(path.name);shutil.rmtree(path)


def upload(conn,value,authorize):
    assert_idle();kind=value['kind'];size=value['size']
    if shutil.disk_usage(STATE).free-size-(MAX_DRIVERS if kind=='drivers' else 0)<RESERVE:
        raise ValueError('Espaço insuficiente para importar o ficheiro e preservar a reserva do APX.')
    IMPORTS.mkdir(parents=True,mode=0o700,exist_ok=True)
    token=str(uuid.uuid4());directory=IMPORTS/token;directory.mkdir(mode=0o700)
    source=directory/('source.iso' if kind=='iso' else 'upload.archive')
    succeeded=False
    try:
        activity('A copiar a ISO…' if kind=='iso' else 'A copiar os drivers…',busy=True,percent=0)
        send(conn,{'ok':True,'upload':True})
        computed=hashlib.sha256();remaining=size;last=time.monotonic()
        with source.open('xb') as out:
            source.chmod(0o600)
            while remaining:
                data=exact(conn,min(1024**2,remaining));out.write(data);computed.update(data);remaining-=len(data)
                if time.monotonic()-last>=1:
                    authorize()
                    if shutil.disk_usage(STATE).free<RESERVE:raise ValueError('A importação parou para preservar a reserva do APX.')
                    activity('A copiar a ISO…' if kind=='iso' else 'A copiar os drivers…',busy=True,percent=round(100*(size-remaining)/size));last=time.monotonic()
            out.flush();os.fsync(out.fileno())
        sha=computed.hexdigest()
        if value['sha256'] and sha!=value['sha256']:raise ValueError('O SHA-256 não corresponde ao valor oficial. A ISO não foi aceite.')
        authorize();activity('A verificar as edições Windows…' if kind=='iso' else 'A verificar os drivers…',busy=True,percent=100)
        record=dict(schema=4,profile='apx-native-source-import-v4',token=token,kind=kind,
                    name=value['name'],size=size,sha256=sha)
        if kind=='iso':record['editions']=editions(source)
        else:
            target=directory/'drivers.tar';normalize_drivers(source,target);target.chmod(0o600)
            from apx_portable_native_io import file_hash
            record['sha256']=file_hash(target);record['size']=target.stat().st_size;source.unlink()
        authorize();assert_idle();atomic(directory/'metadata.json',record)
        index=trusted(INDEX) if INDEX.exists() else {};index[kind]=token;atomic(INDEX,index)
        activity('ISO verificada. Escolhe a edição.' if kind=='iso' else 'Drivers verificados.',busy=False,percent=100)
        succeeded=True;cleanup();return status()
    finally:
        if not succeeded:shutil.rmtree(directory)


def configure(value,authorize):
    assert_idle();iso=metadata(value['iso_token'],'iso');driver=metadata(value['driver_token'],'drivers') if value['driver_token'] else None
    if value['image_index'] not in {item['index'] for item in iso['editions']}:raise ValueError('A edição escolhida não pertence a esta ISO.')
    source=regular(IMPORTS/iso['token']/'source.iso',minimum=1024**3)
    record=dict(schema=4,profile='apx-portable-native-source-v4',iso=str(source),sha256=iso['sha256'],
                image_index=value['image_index'],iso_token=iso['token'],driver_token=value['driver_token'])
    if driver:
        path=regular(IMPORTS/driver['token']/'drivers.tar',maximum=MAX_DRIVERS)
        record.update(driver_archive=str(path),driver_sha256=driver['sha256'])
    authorize();assert_idle();atomic(STATE/'source.json',record)
    atomic(INDEX,dict(iso=iso['token'],drivers=driver['token'] if driver else ''))
    activity('Ficheiros selecionados. Podes verificar o espaço para o Windows.',busy=False,percent=100)
    cleanup();return status()


def handle(conn,peer_module):
    with conn:
        credentials=peer_module.HostServicesPeer(*struct.unpack('3i',conn.getsockopt(socket.SOL_SOCKET,socket.SO_PEERCRED,12)))
        def authorize():
            identity=peer_module.authorize_active_environment_peer(credentials)
            if (identity.name,identity.role)!=('hub','hub'):raise PermissionError('Apenas o Hub ativo pode escolher ficheiros de instalação Windows.')
        try:
            conn.settimeout(5);authorize();value=receive(conn);operation=request(value)
            if operation=='status':result=status()
            else:
                conn.settimeout(1200)
                with locked():
                    authorize()
                    try:result=upload(conn,value,authorize) if operation=='upload' else configure(value,authorize)
                    except Exception as error:
                        activity(str(error)[:300],busy=False,percent=0)
                        raise
            send(conn,{'ok':True,'result':result})
        except Exception as error:
            try:
                send(conn,{'ok':False,'error':str(error)[:300]})
            except OSError:pass


def serve(peer_module):
    if os.geteuid():raise PermissionError('Host root required')
    STATE.mkdir(parents=True,mode=0o700,exist_ok=True);SOCKET.parent.mkdir(parents=True,exist_ok=True)
    # No transfer survives a service restart. Preserve imported sources, clear
    # a stale progress marker only under the shared lifecycle lock.
    with locked():
        activity('Escolhe os ficheiros de instalação Windows.',busy=False,percent=0)
        cleanup()
    if SOCKET.exists():
        if not stat.S_ISSOCK(SOCKET.lstat().st_mode):raise ValueError('Unexpected native media endpoint')
        SOCKET.unlink()
    with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as listener,ThreadPoolExecutor(max_workers=4) as pool:
        listener.bind(str(SOCKET));SOCKET.chmod(0o666);listener.listen(8)
        slots=threading.BoundedSemaphore(8)
        while True:
            conn,_=listener.accept()
            if not slots.acquire(blocking=False):conn.close();continue
            def admitted(connection):
                try:handle(connection,peer_module)
                finally:slots.release()
            pool.submit(admitted,conn)
