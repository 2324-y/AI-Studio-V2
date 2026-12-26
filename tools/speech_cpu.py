import sys
from pathlib import Path
packet=sys.stdin.buffer.read(1920002)
assert 0<len(packet)<=1920000 and len(packet)%2==0
import sys,os,json,stat,hashlib,base64,ctypes,time,re,importlib.metadata as md,math
expected={"model.bin":[483546902,"3e305921506d8872816023e4c273e75d2419fb89b24da97b4fe7bce14170d671"],"config.json":[2370,"b55496ac7940a7ae47d2c01eab40edfd8701feec1229d9cce3b40014383fb828"],"tokenizer.json":[2203239,"fb7b63191e9bb045082c79fd742a3106a12c99513ab30df4a0d47fa6cb6fd0ab"],"vocabulary.txt":[459861,"34ce3fe1c5041027b3f8d42912270993f986dbc4bb34cf27f951e34a1e453913"],"vad":[1245151,"4cbf549b8326f60f80f2536d9eefeb450a9abe83365a098031c89719f1be17d2"]}
dependencies={"faster-whisper":["1.2.1","b85622132a43897972924db98e024c0d40dcec19c577b1ee5640f1bc1b59aada"],"ctranslate2":["4.5.0","aa5aaa75161e8d3930912d313e92d0f76a0beb9ef4c94d16890b414651e24727"],"av":["12.3.0","1f025fe952d8135b5a659a3c76d2ed57084e52ecf4578e2f643070abc7fa9a26"],"numpy":["2.5.4","e2b909d6a37d76c2bc130f528d7fed0c517322bce16dc7846b6a6df30e200403"],"tokenizers":["0.23.3","8ec3972b037a30f856c596f5b40c5045a03dc064eb6d4716e64fe5504f3f1ab9"],"huggingface-hub":["2.4.0","b575d5eabe0b381489db2c163bb382f4ef44588ffbf468a4052719bf161b4211"],"onnxruntime":["1.19.2","2cab155e083e936104ed8ca2f0473efcd04ece72e1cbc6a9d037cb702f9e77cb"],"tqdm":["4.70.1","a5da70b966afea3a759716041bad7187f2ece02c22348cf9e7c0a512bbf15f57"],"pyyaml":["6.0.3","847a701020334386852b6e07bad1053cb0ce3da9ee1846e7e9d02b24e8bb3f8d"],"setuptools":["80.10.2","dbcc9841388b7fb55c2190288fd683b183b0fb557f57a338d86553ef471d287d"],"coloredlogs":["15.0.1","1663baba746f35eefb249d945345d88566cc4f3643863eb31a91258c3cac674c"],"flatbuffers":["25.12.19","9f38239f96faa21522a6aadab6912e1e560708bbe9c9f696a0679c9403fa089e"],"packaging":["26.3","70fdb89fc4d4a9a043bf7372b8972bcc883fddff34ab55e9cf80d73875384763"],"protobuf":["7.36.2","445916389cc3a87d5f815d763192372a17a221339d474cb661523157bf07d61c"],"sympy":["1.14.0","b756c2fbfd5be05ac5bdb0ebca61f55618f30f633ed92d88a5687429313a7595"]}
binaries=[["python.exe",104952,"4d6f5f81a4bca11191c4c7c6b43632694d0a4ce74e068619d8fdc161d469859a"],["python312.dll",6945272,"9a0e3435aaa680d868150f87ab3e388ad2eebc22f87e036155c7b4eda8cd2120"],["transcribe.py",80403,"5d5ffb00018561d3d529b2c72e1d9f5fff055bea725f3cccc7c6c67f5cc8ffe4"],["vad.py",12543,"37a9c774aefdd3162d936b896c8dcf5571b2ed938d65bffecfd631770049a18d"],["silero_vad_v6.onnx",1245151,"4cbf549b8326f60f80f2536d9eefeb450a9abe83365a098031c89719f1be17d2"],["ctranslate2.dll",60922368,"db6d5d704bd5aeda22450403fa11805d14e05b0cdaa7fd9471eaa75686580df1"],["_ext.cp312-win_amd64.pyd",739328,"893399c39231fadba2af88c8aa2f59ae817aa3c567533540942af57032cf62dd"],["onnxruntime_pybind11_state.pyd",15449632,"3173dea6baf0a7a6de237ab45f31b16055e95a700288e216445d1ef0ca53109d"],["onnxruntime.dll",13254192,"ff15eaa2d4a21ba1326b2395e15c071f64c68ba480c7e3f2706b9c49d1da9df3"],["frame.cp312-win_amd64.pyd",83456,"9babf7fa104b0c93b68d9f47bf44377c68231227fe7315928e337ae29c19afbe"],["resampler.cp312-win_amd64.pyd",71680,"4b8730d7a55d906fa8939f1374e8949f13f4d96e639855f3ac01d3a492c219fd"],["tokenizers.pyd",7860736,"cef9accc734aed0f2095ba7c073a48f90cb2f6dfd50e02b22f9f7d75727aadd9"]]
scratch=Path.cwd()
if (not __debug__ or not sys.flags.isolated or not sys.dont_write_bytecode or
        ctypes.windll.shell32.IsUserAnAdmin() or any(k.upper().startswith("PG") for k in os.environ)):
    raise RuntimeError("识别进程权限错误")
assert scratch.stat().st_ino==int(sys.argv[2]) and scratch.resolve()==scratch and not scratch.is_junction()
sys.path.append(str(Path(sys.executable).parent/'Lib/site-packages'))
assert os.environ['CUDA_VISIBLE_DEVICES']=='-1' and os.environ['HF_HUB_OFFLINE']=='1' and os.environ['TRANSFORMERS_OFFLINE']=='1'
assert Path(os.environ['HF_HOME']).parent==scratch
sp=Path(sys.executable).parent/'Lib/site-packages'
rf=Path(sys.argv[1])
assert rf.is_absolute() and rf.resolve()==rf
base=rf/'models/faster-whisper-small/536b0662742c02347bc0e980a01041f333bce120'
vad=sp/'faster_whisper/assets/silero_vad_v6.onnx'
def sha(b):return hashlib.sha256(b).hexdigest()
def digest(p):
 with p.open('rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()
def checkpath(p):
 for q in [*list(p.parents)[::-1],p]:assert not q.lstat().st_file_attributes&1024
 s=p.stat()
 assert stat.S_ISREG(s.st_mode) and s.st_nlink==1
 return s
def identity(st):return sha(str((st.st_dev,st.st_ino,st.st_birthtime_ns)).encode())
pre=time.perf_counter()
assert sys.version_info[:3]==(3,12,10)
ver={}
for k,(v,h) in dependencies.items():
 a=md.distribution(k);m=Path(a._path)/'METADATA'
 assert m.is_relative_to(sp) and a.version==v and digest(m)==h
 ver[k]=v
locs=['python.exe','python312.dll','Lib/site-packages/faster_whisper/transcribe.py','Lib/site-packages/faster_whisper/vad.py','Lib/site-packages/faster_whisper/assets/silero_vad_v6.onnx','Lib/site-packages/ctranslate2/ctranslate2.dll','Lib/site-packages/ctranslate2/_ext.cp312-win_amd64.pyd','Lib/site-packages/onnxruntime/capi/onnxruntime_pybind11_state.pyd','Lib/site-packages/onnxruntime/capi/onnxruntime.dll','Lib/site-packages/av/audio/frame.cp312-win_amd64.pyd','Lib/site-packages/av/audio/resampler.cp312-win_amd64.pyd','Lib/site-packages/tokenizers/tokenizers.pyd']
for f,(n,sz,h) in zip(locs,binaries,strict=True):
 p=Path(sys.executable).parent/f;assert p.name==n and checkpath(p).st_size==sz and digest(p)==h
manifest=rf/'manifest.json'
if len(sys.argv)==5:
 assert sys.argv[4]=='registered-acceptance/1' and rf.name=='resources' and rf.parent.parent.name=='RELEASE-03'
 assert digest(manifest)==sys.argv[3] and json.loads(manifest.read_bytes())['profile']==sys.argv[4]
elif len(sys.argv)==4:
 assert rf.name=='resources' and rf.parent.parent.name=='RELEASE-03'
 assert digest(manifest)==sys.argv[3] and json.loads(manifest.read_bytes())['profile']=='closed/1'
else:
 assert len(sys.argv)==3 and digest(manifest)=='d0418bd309bc14b60baa3d81d9321628b637a6cec510a3e4b9dcf6bb06b3394d'
frozen={Path(t['key']).name:t['identity'] for t in json.loads(manifest.read_bytes())['items']if t['id']in ['P037','P038','P039','P040']and t['active']==False}
assert len(frozen)==4
paths={n:base/n if n!='vad' else vad for n in expected}
def preflight(fs,exp):
 for k in ('tokenizer.json','vad','config.json','vocabulary.txt','model.bin'):
    if k not in fs or not fs[k].is_file():raise ValueError('missing '+k)
    assert fs[k]==paths[k]
    st=checkpath(fs[k])
    if k!='vad':assert identity(st)==frozen[k]
    if st.st_size!=exp[k][0] or digest(fs[k])!=exp[k][1]:raise ValueError('hash '+k)
 assert set(f.name for f in base.iterdir())==set(frozen)
preflight(paths,expected)
network=[]
def guard(event,args):
 if event in ('socket.connect','socket.getaddrinfo','socket.gethostbyname','socket.sendto','socket.bind','socket.sendmsg','subprocess.Popen','os.system'):
    network.append(event);raise RuntimeError('external action blocked')
 if event=='open' and isinstance(args[0],str):
    p=Path(args[0])
    if p.name in ('model.bin','tokenizer.json','vocabulary.txt') and p.parent!=base:raise RuntimeError('alternate model')
    if p.suffix=='.onnx' and p!=vad:raise RuntimeError('other vad')
sys.addaudithook(guard)
import numpy as np, av, onnxruntime as ort, tokenizers, ctranslate2, huggingface_hub, tqdm
import faster_whisper as fw
from faster_whisper import WhisperModel
from faster_whisper.vad import get_vad_model
imported={}
for p in (np,av,ort,tokenizers,ctranslate2,huggingface_hub,tqdm,fw):
 assert Path(p.__file__).is_relative_to(sp)
 key=p.__name__.replace('_','-')
 imported[key]=str(getattr(p,'__version__',md.version(key)))
 assert imported[key]==ver[key],(key,imported[key],ver[key])
start=time.perf_counter()
model=WhisperModel(str(base),device='cpu',compute_type='int8',cpu_threads=2,num_workers=1,local_files_only=True)
load=time.perf_counter()-start
assert model.model.device=='cpu' and 'int8' in model.model.compute_type.lower()
vads=get_vad_model().session
assert Path(vads._model_path)==vad and digest(vad)==expected['vad'][1] and vads.get_providers()==['CPUExecutionProvider']
feat=model.feature_extractor
feature={f:getattr(feat,f) for f in ('sampling_rate','n_fft','hop_length','chunk_length','n_samples','nb_max_frames','time_per_frame')}
feature['melShape']=list(feat.mel_filters.shape)
assert not (base/'preprocessor_config.json').exists() and model.feat_kwargs=={}

import random
random.seed(1402);np.random.seed(1402);ctranslate2.set_random_seed(1402)
v=np.frombuffer(packet,dtype='<i2').astype(np.float32)/32768.0
assert len(v)<=960000 and np.all(np.isfinite(v))
segments,info=model.transcribe(v,beam_size=1,word_timestamps=True,condition_on_previous_text=False,vad_filter=True,task='transcribe')
rows=[]
for seg in segments:
    assert seg.words and ''.join(w.word for w in seg.words).strip()==seg.text.strip()
    for word in seg.words:
        rows.append([float(word.start),float(word.end),word.word,float(word.probability)])
assert not network and 0<len(rows)<=4096
print(json.dumps(dict(language=info.language,confidence=info.language_probability,rows=rows,
    seconds=time.perf_counter()-pre,pcm=sha(packet),engine=expected['model.bin'][1],vad=expected['vad'][1],
    device=model.model.device,net=network),allow_nan=False))
