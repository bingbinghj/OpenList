#!/usr/bin/env python3
"""Linux installer for the independent OpenList Lite site."""
import argparse
import getpass
import hashlib
import http.client
import json
import os
from pathlib import Path
import platform
import pwd
import re
import shlex
import shutil
import socket
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request

REPO = os.environ.get('OPENLIST_LITE_REPO', 'bingbinghj/OpenList')
MARKER = '# Managed by OpenList Lite'
SYSTEMD = Path('/etc/systemd/system')

def say(message):
    print(message, flush=True)

def run(args, check=True, input=None, quiet=False, timeout=300, cwd=None, env=None):
    result = subprocess.run([str(arg) for arg in args], input=input, text=True,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout,
                            cwd=cwd, env=env)
    if check and result.returncode:
        raise RuntimeError(f'执行失败：{shlex.join([str(x) for x in args])}\n{result.stderr.strip()}')
    if not quiet and result.stdout.strip():
        say(result.stdout.strip())
    return result

def write(path, content, mode=0o644):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as file:
        tmp = Path(file.name)
        file.write(content.encode() if isinstance(content, str) else content)
        file.flush()
        os.fsync(file.fileno())
    try:
        tmp.chmod(mode)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)

def save(path, content):
    write(path, json.dumps(content, ensure_ascii=False, indent=2) + '\n', 0o600)

def read(path, default=None):
    path = Path(path)
    return json.loads(path.read_text(encoding='utf-8')) if path.exists() else default

def fetch(url, target=None):
    request = urllib.request.Request(url, headers={'User-Agent':'OpenList-Lite-Installer/1.0'})
    with urllib.request.urlopen(request, timeout=40) as response:
        if target is None:
            return response.read()
        with Path(target).open('wb') as output:
            shutil.copyfileobj(response, output)

def port(value):
    value = int(value)
    if not 1 <= value <= 65535:
        raise ValueError('端口必须介于 1 和 65535。')
    return value

def safe_path(value):
    if not Path(value).is_absolute():
        raise ValueError('目录须为绝对路径。')
    path = Path(value).resolve()
    if path in (Path('/'), Path('/etc'), Path('/usr'), Path('/usr/local'), Path('/var'), Path('/var/lib'), Path('/opt'), Path('/home'), Path('/root'), Path('/tmp')) or not re.fullmatch(r'/[A-Za-z0-9_./-]+', str(path)):
        raise ValueError('目录须为绝对路径，不能是根目录或包含空格。')
    return path

def active(service):
    return run(['systemctl','is-active','--quiet',service],check=False,quiet=True).returncode == 0

def start_service(service, restart=False):
    # An explicit management action can follow several failed automatic retries.
    run(['systemctl','reset-failed',service],check=False,quiet=True)
    run(['systemctl','restart' if restart else 'start',service],quiet=True)

def wait_http(url, service):
    parsed = urllib.parse.urlsplit(url)
    for _ in range(50):
        conn = None
        try:
            conn = http.client.HTTPConnection(parsed.hostname, parsed.port, timeout=2)
            conn.request('GET', parsed.path or '/')
            result = conn.getresponse()
            body = result.read(4096)
            if result.status == 200 and json.loads(body).get('data', {}).get('initialized') is True and active(service):
                return
        except (OSError, http.client.HTTPException, ValueError, AttributeError):
            pass
        finally:
            if conn is not None:
                conn.close()
        time.sleep(.2)
    raise RuntimeError('服务启动后 HTTP 检查失败：' + url)

def require_system():
    if platform.system() != 'Linux' or os.geteuid() != 0:
        raise RuntimeError('请在 Linux 上以 root 运行。')
    if Path('/proc/1/comm').read_text().strip() != 'systemd':
        raise RuntimeError('当前安装器需要 systemd，支持 Debian/Ubuntu。')
    if not shutil.which('apt-get'):
        raise RuntimeError('当前安装器支持使用 apt 的 Debian/Ubuntu。')

def lite_paths(args):
    if not re.fullmatch(r'[a-z][a-z0-9-]{1,31}', args.service):
        raise ValueError('服务名不合法。')
    prefix = safe_path(args.prefix or '/opt/' + args.service)
    state = read(prefix / '.install.json', {})
    if (prefix / '.install.json').exists() and (not isinstance(state, dict) or
            state.get('owner') != 'openlist-lite' or state.get('service') != args.service):
        raise RuntimeError('安装标记不属于本服务，拒绝覆盖：' + str(prefix))
    data = safe_path(args.data or state.get('data') or '/var/lib/' + args.service)
    if prefix == data or prefix in data.parents or data in prefix.parents:
        raise ValueError('程序目录与账号数据目录不能相同或互相包含。')
    listen_port = port(args.port or state.get('port',5244))
    return prefix, data, listen_port

def archive_for(args, temp):
    arch = {'x86_64':'amd64','aarch64':'arm64'}.get(platform.machine())
    if not arch:
        raise RuntimeError('预编译包目前支持 amd64 和 arm64。')
    asset = f'openlist-lite-linux-{arch}.tar.gz'
    if args.artifact:
        archive = Path(args.artifact).resolve()
        if not args.sha256_file:
            raise ValueError('离线安装需要同时提供 --sha256-file。')
        sums = Path(args.sha256_file).read_text()
        asset = archive.name
    else:
        if not re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+', args.repo):
            raise ValueError('仓库格式应为 owner/repo。')
        version = args.version
        if version == 'latest':
            releases = json.loads(fetch(f'https://api.github.com/repos/{args.repo}/releases?per_page=30'))
            release = next((item for item in releases if item['tag_name'].startswith('lite-v') and not item['draft'] and not item['prerelease']), None)
            if not release:
                raise RuntimeError('仓库中还没有发布精简版二进制。')
            version = release['tag_name']
        if not re.fullmatch(r'lite-v[0-9]+\.[0-9]+\.[0-9]+(?:[.-][a-zA-Z0-9.-]+)?',version):
            raise ValueError('精简版版本号应为 lite-vX.Y.Z。')
        base = f'https://github.com/{args.repo}/releases/download/{version}/'
        archive = Path(temp) / asset
        fetch(base + asset, archive)
        sums = fetch(base + 'sha256sums.txt').decode()
    expected = next((line.split()[0] for line in sums.splitlines() if len(line.split()) == 2 and line.split()[1].lstrip('*') == asset),None)
    if not expected or hashlib.sha256(archive.read_bytes()).hexdigest() != expected:
        raise RuntimeError('安装包 SHA-256 校验失败。')
    try:
        with tarfile.open(archive,'r:gz') as tar:
            members = [item for item in tar.getmembers() if item.name == 'openlist-lite']
            if len(members) != 1 or not members[0].isfile() or not 64 <= members[0].size <= 30*1024*1024:
                raise RuntimeError('安装包没有唯一、合法的精简版程序。')
            binary = tar.extractfile(members[0]).read()
    except tarfile.TarError as error:
        raise RuntimeError('安装包格式无效。') from error
    if binary[:6] != b'\x7fELF\x02\x01' or int.from_bytes(binary[18:20],'little') != (62 if arch == 'amd64' else 183):
        raise RuntimeError('二进制架构与服务器不匹配。')
    result = Path(temp) / 'openlist-lite'
    result.write_bytes(binary)
    result.chmod(0o755)
    run([result,'version'],quiet=True)
    return result

def install_lite(args):
    prefix, data, listen_port = lite_paths(args)
    binary, unit = prefix/'openlist-lite', SYSTEMD/(args.service+'.service')
    if prefix.exists() and any(prefix.iterdir()) and not (prefix/'.install.json').exists():
        raise RuntimeError('安装目录已存在其他内容，拒绝覆盖：'+str(prefix))
    if unit.exists() and MARKER not in unit.read_text():
        raise RuntimeError('服务名已被其他软件使用：'+args.service)
    wrapper = Path('/usr/local/bin/ol-lite') if args.service == 'openlist-lite' else None
    if wrapper and wrapper.exists() and MARKER not in wrapper.read_text(errors='replace'):
        raise RuntimeError('ol-lite 命令已被其他软件使用。')
    was_active = active(args.service)
    if was_active and not unit.exists():
        raise RuntimeError('已有同名服务不是本安装器管理的服务。')
    was_enabled = run(['systemctl','is-enabled','--quiet',args.service],check=False,quiet=True).returncode == 0
    with tempfile.TemporaryDirectory(prefix='openlist-download-') as temp:
        downloaded = archive_for(args,temp)
        prefix.mkdir(parents=True,exist_ok=True)
        prefix.chmod(0o755)
        old_binary = binary.read_bytes() if binary.exists() else None
        old_unit = unit.read_bytes() if unit.exists() else None
        old_config = (data/'config.json').read_bytes() if (data/'config.json').exists() else None
        previous_port = urllib.parse.urlsplit('http://' + json.loads(old_config)['listen']).port if old_config else None
        if not was_active or previous_port != listen_port:
            try:
                with socket.socket() as probe:
                    probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                    probe.bind(('127.0.0.1', listen_port))
            except OSError as error:
                raise RuntimeError(f'本机端口 {listen_port} 已被占用，原服务保持不变。') from error
        snapshots = {path:path.read_bytes() if path.exists() else None for path in
                     [prefix/'manager.py',prefix/'.install.json'] + ([wrapper] if wrapper else [])}
        if run(['getent','passwd',args.service],check=False,quiet=True).returncode:
            run(['useradd','--system','--user-group','--home-dir',data,'--shell','/usr/sbin/nologin',args.service],quiet=True)
        user = pwd.getpwnam(args.service)
        if user.pw_uid == 0:
            raise RuntimeError('站点必须使用独立的非 root 用户。')
        data.mkdir(parents=True,exist_ok=True)
        data.chmod(0o700)
        os.chown(data,user.pw_uid,user.pw_gid)
        if was_active:
            run(['systemctl','stop',args.service],quiet=True)
        try:
            write(binary,downloaded.read_bytes(),0o755)
            if not (data/'users.json').exists():
                init = [binary,'init','--data',data,'--listen',f'127.0.0.1:{listen_port}']
                if args.site_url:
                    init += ['--site-url',args.site_url]
                run(['runuser','-u',args.service,'--',*init])
            else:
                cfg = read(data/'config.json')
                cfg['listen'] = f'127.0.0.1:{listen_port}'
                # 旧版本可能允许游客；更新时只关闭该权限，其他站点设置和账号保持原值。
                cfg['guest_enabled'] = False
                if args.site_url:
                    cfg['public_url'] = args.site_url
                save(data/'config.json',cfg)
                os.chown(data/'config.json',user.pw_uid,user.pw_gid)
            write(prefix/'manager.py',Path(__file__).read_bytes(),0o755)
            write(unit,f'''{MARKER}
[Unit]
Description=OpenList Lite
After=network.target
[Service]
Type=simple
User={args.service}
Group={user.pw_gid}
WorkingDirectory={data}
ExecStart={binary} serve --data {data}
Environment=GOMAXPROCS=1
Environment=GOMEMLIMIT=32MiB
Environment=GOGC=50
Restart=on-failure
RestartSec=3
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=strict
ProtectHome=true
ReadWritePaths={data}
UMask=0077
[Install]
WantedBy=multi-user.target
''')
            run(['systemctl','daemon-reload'],quiet=True)
            run(['systemctl','enable',args.service],quiet=True)
            start_service(args.service)
            wait_http(f'http://127.0.0.1:{listen_port}/api/public/init/status', args.service)
            if wrapper:
                common = shlex.join(['--prefix',str(prefix),'--data',str(data),'--service',args.service])
                write(wrapper,f'#!/bin/sh\n{MARKER}\nexec python3 {shlex.quote(str(prefix/"manager.py"))} lite "$@" {common}\n',0o755)
            save(prefix/'.install.json',{'service':args.service,'data':str(data),'port':listen_port,'repo':args.repo,'owner':'openlist-lite'})
            say(f'安装完成：{args.service}，仅监听 127.0.0.1:{listen_port}。')
        except Exception:
            run(['systemctl','stop',args.service],check=False,quiet=True)
            if old_binary is not None:
                write(binary,old_binary,0o755)
            else:
                binary.unlink(missing_ok=True)
            if old_unit is not None:
                write(unit,old_unit)
            else:
                unit.unlink(missing_ok=True)
            if old_config is not None:
                write(data/'config.json',old_config,0o600)
                os.chown(data/'config.json',user.pw_uid,user.pw_gid)
            for path,content in snapshots.items():
                if content is None:
                    path.unlink(missing_ok=True)
                else:
                    write(path,content,0o600 if path.name=='.install.json' else 0o755)
            if not was_enabled:
                run(['systemctl','disable',args.service],check=False,quiet=True)
            run(['systemctl','daemon-reload'],quiet=True)
            if was_active:
                start_service(args.service)
            raise

def remove_lite(args):
    prefix,data,_ = lite_paths(args)
    state = read(prefix/'.install.json',{})
    if state.get('owner') != 'openlist-lite' or state.get('service') != args.service:
        raise RuntimeError('没有找到由本安装器管理的安装目录。')
    if args.purge and str(data) != state.get('data'):
        raise RuntimeError('数据目录校验失败。')
    unit = SYSTEMD/(args.service+'.service')
    if unit.exists() and MARKER not in unit.read_text():
        raise RuntimeError('同名服务已经被替换，拒绝停止或删除它。')
    if not args.yes and input('卸载精简站点？默认保留账号数据。[y/N] ').lower() != 'y':
        return
    run(['systemctl','disable','--now',args.service],check=False,quiet=True)
    run(['systemctl','reset-failed',args.service],check=False,quiet=True)
    unit.unlink(missing_ok=True)
    run(['systemctl','daemon-reload'],quiet=True)
    shutil.rmtree(prefix)
    if args.service == 'openlist-lite' and Path('/usr/local/bin/ol-lite').exists() and MARKER in Path('/usr/local/bin/ol-lite').read_text():
        Path('/usr/local/bin/ol-lite').unlink()
    if args.purge:
        if data.exists():
            shutil.rmtree(data)
    say('已卸载精简服务。'+('已清除账号数据。' if args.purge else '账号数据保留在 '+str(data)))
def menu(args):
    choices={'1':'install','2':'update','3':'uninstall','4':'status','5':'passwd','6':'start','7':'stop','8':'restart','9':'logs','0':'exit'}
    say('\nOpenList Lite 管理\n1. 安装\n2. 更新\n3. 卸载\n4. 状态\n5. 修改密码\n6. 启动\n7. 停止\n8. 重启\n9. 日志\n0. 退出\n')
    selected=input('请选择：').strip()
    if selected=='0':
        return
    if selected not in choices:
        raise ValueError('无效选择。')
    args.action=choices[selected]
    dispatch(args)

def dispatch(args):
    require_system()
    if args.action=='menu':
        menu(args)
    elif args.action in ('install','update'):
        install_lite(args)
    elif args.action=='uninstall':
        remove_lite(args)
    elif args.action in ('status','start','stop','restart','logs'):
        if args.action=='status':
            run(['systemctl','status',args.service,'--no-pager'],check=False)
        elif args.action in ('start','stop','restart'):
            if args.action == 'stop':
                run(['systemctl','stop',args.service])
            else:
                start_service(args.service, restart=args.action == 'restart')
        else:
            run(['journalctl','-u',args.service,'-n','40','--no-pager'])
    elif args.action in ('passwd','useradd'):
        prefix,data,_=lite_paths(args)
        username=args.username or input('账号名 [admin]：').strip() or 'admin'
        password=getpass.getpass('新密码（至少 12 字符，留空随机生成）：')
        running=active(args.service)
        if running:
            run(['systemctl','stop',args.service],quiet=True)
        try:
            command=['runuser','-u',args.service,'--',prefix/'openlist-lite',args.action,'--data',data,'--username',username]
            if password:
                command+=['--password-stdin']
            run(command,input=password+'\n' if password else None)
        finally:
            if running:
                start_service(args.service)
    else:
        raise ValueError('未知管理动作。使用 --help 查看参数，或不带动作打开菜单。')

def parser():
    result=argparse.ArgumentParser(description='OpenList Lite installer')
    result.add_argument('target',choices=['lite'])
    result.add_argument('action',nargs='?',default='menu')
    result.add_argument('--repo',default=REPO)
    result.add_argument('--version',default='latest')
    result.add_argument('--artifact')
    result.add_argument('--sha256-file')
    result.add_argument('--service',default='openlist-lite')
    result.add_argument('--prefix')
    result.add_argument('--data')
    result.add_argument('--port',type=port)
    result.add_argument('--site-url')
    result.add_argument('--username')
    result.add_argument('--yes',action='store_true')
    result.add_argument('--purge',action='store_true')
    return result

if __name__=='__main__':
    try:
        dispatch(parser().parse_args())
    except (ValueError,RuntimeError,OSError,subprocess.TimeoutExpired) as error:
        print('错误：'+str(error),file=sys.stderr)
        sys.exit(1)
