"""Offline packaging only. No upload or deployment."""
import gzip,hashlib,io,pathlib,tarfile
root=pathlib.Path(__file__).resolve().parents[1]
files=['app.py','probe.py','install.sh','requirements.txt']; out=root/'poc'/'poc-v1.tar.gz'
with out.open('wb') as f:
    with gzip.GzipFile(filename='',fileobj=f,mode='wb',mtime=0) as gz:
        with tarfile.open(fileobj=gz,mode='w') as tar:
            for name in files:
                data=(root/'poc'/name).read_bytes(); info=tarfile.TarInfo(name);info.size=len(data);info.mode=0o755 if name=='install.sh' else 0o644;info.mtime=0;tar.addfile(info,io.BytesIO(data))
print('Offline release SHA-256:',hashlib.sha256(out.read_bytes()).hexdigest())
