#!/usr/bin/env python3
"""Unprivileged Hub GUI client; stream selected local files, never a Host path."""
import argparse
import json
import os
from pathlib import Path
import socket
import signal
import stat
import struct
import sys
import tarfile
import tempfile
from urllib.parse import urlsplit,unquote

SOCKET='/run/apx/native-source-v4/source.sock'
MAX_DRIVERS=4*1024**3


def read(conn,count):
    data=bytearray()
    while len(data)<count:
        chunk=conn.recv(min(65536,count-len(data)))
        if not chunk:raise ValueError('A ligação aos ficheiros de instalação foi interrompida.')
        data.extend(chunk)
    return bytes(data)


def response(conn):
    size=struct.unpack('!I',read(conn,4))[0]
    if not 0<size<=65536:raise ValueError('Resposta de ficheiros inválida.')
    value=json.loads(read(conn,size))
    if value.get('ok') is not True:raise ValueError(value.get('error','A importação não foi aceite.'))
    return value


def local_path(value):
    url=urlsplit(value)
    if url.scheme:
        if url.scheme!='file' or url.netloc not in {'','localhost'} or url.query or url.fragment:
            raise ValueError('Escolhe um ficheiro local ou de uma pen USB acessível no Hub.')
        value=unquote(url.path)
    path=Path(value)
    if not path.is_absolute() or '\0' in value:raise ValueError('Caminho de ficheiro inválido.')
    return path


def pack_folder(folder,destination):
    total=0;count=0;inf=False
    with tarfile.open(destination,'w') as package:
        for parent,dirs,files in os.walk(folder,followlinks=False):
            for name in dirs:
                if (Path(parent)/name).is_symlink():raise ValueError('A pasta de drivers não pode conter ligações.')
            for name in sorted(files):
                source=Path(parent)/name
                fd=os.open(source,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK|os.O_CLOEXEC)
                with os.fdopen(fd,'rb') as stream:
                    before=os.fstat(stream.fileno())
                    if not stat.S_ISREG(before.st_mode):raise ValueError('A pasta só pode conter ficheiros normais.')
                    total+=before.st_size;count+=1
                    if total>MAX_DRIVERS-16*1024**2 or count>10000:raise ValueError('A pasta de drivers excede o limite de 4 GiB.')
                    item=tarfile.TarInfo(str(source.relative_to(folder)));item.size=before.st_size;item.mode=0o644
                    package.addfile(item,stream)
                    after=os.fstat(stream.fileno())
                    if (before.st_size,before.st_mtime_ns)!=(after.st_size,after.st_mtime_ns):raise ValueError('Um driver mudou durante a leitura. Tenta novamente.')
                    inf|=source.suffix.lower()=='.inf'
    if not inf:raise ValueError('Escolhe uma pasta de drivers com ficheiros .inf, .sys e .cat.')


def exchange(value,path=None):
    stream=None
    try:
        if path is not None:
            fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK|os.O_CLOEXEC)
            stream=os.fdopen(fd,'rb');info=os.fstat(fd)
            if not stat.S_ISREG(info.st_mode):raise ValueError('Escolhe um ficheiro normal.')
            value.update(size=info.st_size)
        with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as conn:
            conn.settimeout(1200);conn.connect(SOCKET)
            data=json.dumps(value).encode();conn.sendall(struct.pack('!I',len(data))+data)
            first=response(conn)
            if stream is not None:
                if first.get('upload') is not True:raise ValueError('A transferência não foi autorizada.')
                remaining=value['size']
                while remaining:
                    data=stream.read(min(1024**2,remaining))
                    if not data:raise ValueError('O ficheiro mudou durante a transferência.')
                    conn.sendall(data);remaining-=len(data)
                after=os.fstat(stream.fileno())
                if (info.st_size,info.st_mtime_ns)!=(after.st_size,after.st_mtime_ns):
                    conn.shutdown(socket.SHUT_RDWR);raise ValueError('O ficheiro mudou. Seleciona-o novamente.')
                first=response(conn)
            return first['result']
    finally:
        if stream is not None:stream.close()


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action',choices=['status','upload','configure'])
    parser.add_argument('--kind',choices=['iso','drivers']);parser.add_argument('--path');parser.add_argument('--sha256',default='')
    parser.add_argument('--iso-token');parser.add_argument('--driver-token',default='');parser.add_argument('--image-index',type=int)
    args=parser.parse_args()
    if args.action=='status':result=exchange({'operation':'status'})
    elif args.action=='configure':
        result=exchange(dict(operation='configure',iso_token=args.iso_token,driver_token=args.driver_token,image_index=args.image_index))
    else:
        if not args.kind or not args.path:parser.error('upload requires --kind and --path')
        path=local_path(args.path)
        value=dict(operation='upload',kind=args.kind,name=path.name,size=0,sha256=args.sha256.strip().lower())
        if path.is_dir():
            if path.is_symlink() or args.kind!='drivers':raise ValueError('Seleciona uma ISO ou uma pasta real de drivers.')
            with tempfile.TemporaryDirectory(prefix='apx-drivers-') as directory:
                archive=Path(directory)/'drivers.tar';pack_folder(path,archive);result=exchange(value,archive)
        else:result=exchange(value,path)
    print(json.dumps(result,ensure_ascii=True))


if __name__=='__main__':
    def cancelled(signum,frame):raise KeyboardInterrupt
    signal.signal(signal.SIGTERM,cancelled)
    try:main()
    except KeyboardInterrupt:
        print('Importação cancelada.',file=sys.stderr);raise SystemExit(130)
    except Exception as error:
        print(str(error),file=sys.stderr);raise SystemExit(2)
