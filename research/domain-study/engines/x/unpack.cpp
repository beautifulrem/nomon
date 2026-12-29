// unpack OLDDIR PATCHFILE OUTDIR [MAX_BYTES]
#include <lzma.h>
#include <brotli/decode.h>
#include <vector>
#include <string>
#include <cstdio>
#include <cstdlib>
#include <cstdint>
#include <cstring>
#include <cerrno>
#include <fcntl.h>
#include <sys/stat.h>
#include <unistd.h>
using namespace std;
typedef uint8_t u8;typedef uint16_t u16; typedef uint32_t u32;typedef int32_t i32; typedef uint64_t u64; typedef int64_t i64;

static constexpr u64 MAX_STUDY_OUT_BYTES = 1ULL << 30;
static void need(bool ok){if(!ok)exit(1);}
static void need_limit(bool ok){if(!ok){fprintf(stderr,"Error: size exceeds byte limit\n");exit(1);}}
static u64 parse_max_bytes(int argc,char**argv,int idx){
  if(argc<=idx)return MAX_STUDY_OUT_BYTES;
  char*end=nullptr;errno=0;
  unsigned long long v=strtoull(argv[idx],&end,10);
  need(errno==0&&end&&*end=='\0'&&v>0);
  return u64(v);
}
static vector<u8> readfile(const string&p,bool allow_missing=false){
  FILE*f=fopen(p.c_str(),"rb");
  if(!f){if(allow_missing&&errno==ENOENT)return {};exit(1);}
  if(fseek(f,0,SEEK_END)!=0){fclose(f);exit(1);}
  long n=ftell(f);
  if(n<0||fseek(f,0,SEEK_SET)!=0){fclose(f);exit(1);}
  vector<u8>b((size_t)n);
  if(n>0&&fread(b.data(),1,(size_t)n,f)!=(size_t)n){fclose(f);exit(1);}
  if(fclose(f)!=0)exit(1);
  return b;
}
static void check_rel_path(const string&p){
  if(p.empty()||p[0]=='/')exit(1);
  size_t st=0;
  while(st<=p.size()){
    size_t sl=p.find('/',st),en=(sl==string::npos)?p.size():sl,ln=en-st;
    if(ln==0||(ln==1&&p[st]=='.')||(ln==2&&p[st]=='.'&&p[st+1]=='.'))exit(1);
    for(size_t i=st;i<en;i++)if(p[i]=='\0')exit(1);
    if(sl==string::npos)break;
    st=sl+1;
  }
}
static int open_root_dir(const string&out){
  if(mkdir(out.c_str(),0755)!=0&&errno!=EEXIST)exit(1);
  int fd=open(out.c_str(),O_RDONLY|O_DIRECTORY);
  need(fd>=0);
  return fd;
}
static int open_parent_nofollow(int root_fd,const string&rel,string&leaf){
  check_rel_path(rel);
  int cur=dup(root_fd);need(cur>=0);
  size_t st=0;
  for(;;){
    size_t sl=rel.find('/',st);
    if(sl==string::npos){leaf=rel.substr(st);return cur;}
    string comp=rel.substr(st,sl-st);
    if(mkdirat(cur,comp.c_str(),0755)!=0&&errno!=EEXIST){close(cur);exit(1);}
    int nx=openat(cur,comp.c_str(),O_RDONLY|O_DIRECTORY|O_NOFOLLOW);
    close(cur);need(nx>=0);cur=nx;st=sl+1;
  }
}
static void write_confined(int root_fd,const string&rel,const vector<u8>&b,u64&written_total,u64 max_bytes){
  need_limit(b.size()<=max_bytes&&b.size()<=max_bytes-written_total);
  written_total+=b.size();
  string leaf;int pfd=open_parent_nofollow(root_fd,rel,leaf);
  int fd=openat(pfd,leaf.c_str(),O_WRONLY|O_CREAT|O_TRUNC|O_NOFOLLOW,0644);
  close(pfd);need(fd>=0);
  size_t off=0;
  while(off<b.size()){ssize_t n=write(fd,b.data()+off,b.size()-off);if(n<=0){close(fd);exit(1);}off+=size_t(n);}
  need(close(fd)==0);
}
static u64 getv(const u8*&p,const u8*end){u64 v=0;int s=0;while(true){if(p>=end||s>=64)exit(1);u8 b=*p++;v|=u64(b&127)<<s;if(!(b&128))break;s+=7;}return v;}
static i64 getsv(const u8*&p,const u8*end){u64 v=getv(p,end);return i64((v>>1)^u64(-i64(v&1)));}
static vector<u8> brdec(const u8*in,size_t insz,size_t outsz){
  vector<u8>out(outsz);size_t os=outsz;
  if(BrotliDecoderDecompress(insz,in,&os,out.data())!=BROTLI_DECODER_RESULT_SUCCESS){fprintf(stderr,"brdec fail\n");exit(1);}
  out.resize(os);return out;
}
static vector<u8> xzdec(const u8*in,size_t insz,size_t outsz){
  vector<u8>out(outsz);size_t ip=0,op=0;u64 ml=UINT64_MAX;
  if(lzma_stream_buffer_decode(&ml,0,nullptr,in,&ip,insz,out.data(),&op,outsz)!=LZMA_OK){fprintf(stderr,"xzdec fail\n");exit(1);}
  out.resize(op);return out;
}

#include "tx.h"

int main(int argc,char**argv){
  if(argc!=4&&argc!=5){fprintf(stderr,"Usage: %s OLDDIR PATCHFILE OUTDIR [MAX_BYTES]\n",argv[0]);return 1;}
  string A=argv[1],OUT=argv[3];
  u64 max_bytes=parse_max_bytes(argc,argv,4);
  u64 stream_budget=max_bytes>(UINT64_MAX/4)?UINT64_MAX:max_bytes*4;
  u64 stream_used=0;
  vector<u8> pf=readfile(argv[2]);
  const u8*pp=pf.data(),*pend=pf.data()+pf.size();
  auto next_blk=[&](u64&cl,u64&sl)->const u8*{
    if(size_t(pend-pp)<16)exit(1);
    cl=ru64(pp);pp+=8;sl=ru64(pp);pp+=8;
    need_limit(sl<=max_bytes&&sl<=stream_budget-stream_used);
    if(cl>size_t(pend-pp))exit(1);
    stream_used+=sl;
    const u8*r=pp;pp+=cl;return r;
  };
  u64 xal,sal,xdl,sdl,xrl,srl,xpl,spl;
  const u8*xa=next_blk(xal,sal);
  const u8*xd=next_blk(xdl,sdl);
  const u8*xr=next_blk(xrl,srl);
  const u8*xp=next_blk(xpl,spl);
  vector<u8> sA=xzdec(xa,xal,sal),sR=xzdec(xr,xrl,srl),sP=xzdec(xp,xpl,spl),sD=xzdec(xd,xdl,sdl);

  const u8*s=sA.data(),*sAend=sA.data()+sA.size();
  u64 hl=getv(s,sAend);
  need(hl<=size_t(sAend-s));
  const u8*hdrp=s,*hdrend=s+hl;
  vector<string> paths;vector<int> kinds,elfs;
  vector<u64> nsz,nopsv,dl,rl,ol;vector<vector<u8>> fhs;
  while(hdrp<hdrend){
    u64 nl=getv(hdrp,hdrend);
    need(nl<=size_t(hdrend-hdrp));
    paths.push_back(string((const char*)hdrp,nl));hdrp+=nl;
    need(hdrp<hdrend);
    u8 k=*hdrp++;kinds.push_back(k);
    if(k==1){
      u64 ef=getv(hdrp,hdrend);elfs.push_back((int)ef);
      if(ef){u64 fl=getv(hdrp,hdrend);need(fl<=size_t(hdrend-hdrp));fhs.push_back(vector<u8>(hdrp,hdrp+fl));hdrp+=fl;}else fhs.push_back({});
      nsz.push_back(getv(hdrp,hdrend));nopsv.push_back(getv(hdrp,hdrend));dl.push_back(getv(hdrp,hdrend));rl.push_back(getv(hdrp,hdrend));ol.push_back(getv(hdrp,hdrend));getv(hdrp,hdrend);
    } else {elfs.push_back(0);fhs.push_back({});nsz.push_back(0);nopsv.push_back(0);dl.push_back(0);rl.push_back(0);ol.push_back(0);}
  }
  u64 opsLen=getv(hdrp,sAend);
  need(opsLen<=size_t(sAend-hdrp));
  const u8*ops=hdrp,*opsEnd=hdrp+opsLen;
  const u8*plP=sP.data(),*plEnd=sP.data()+sP.size();
  const u8*dP=sD.data(),*dEnd=sD.data()+sD.size();
  const u8*rP=sR.data(),*rEnd=sR.data()+sR.size();
  int out_fd=open_root_dir(OUT);
  u64 written_total=0;
  size_t fi=0;
  for(auto&rel:paths){
    check_rel_path(rel);
    if(kinds[fi]==0){vector<u8>b=readfile(A+"/"+rel);write_confined(out_fd,rel,b,written_total,max_bytes);fi++;continue;}
    vector<u8> old=readfile(A+"/"+rel,true);
    u64 n=nsz[fi],no=nopsv[fi];
    need_limit(n<=max_bytes&&n<=max_bytes-written_total);
    Tx tx;tx.O=old.data();tx.m=old.size();
    bool elf=elfs[fi]&&parseElf(tx,old.data(),old.size());
    if(elf){
      const u8*fp=fhs[fi].data(),*fend=fp+fhs[fi].size();u64 ns=getv(fp,fend);
      for(u64 i=0;i<ns;i++){u64 o0=getv(fp,fend),sz=getv(fp,fend);i64 d=getsv(fp,fend);tx.nsg.push_back({o0,o0+sz,d});}
      tx.strN=getv(fp,fend);tx.dynN=getv(fp,fend);
    }
    // parse ops list
    vector<XOp> all;struct LO{u64 len,q;u8 kind;};vector<LO> oplist;
    {
      need(ol[fi]<=size_t(opsEnd-ops));
      const u8*op2=ops,*opLim=ops+ol[fi];u64 curO=0,curN=0;
      for(u64 k=0;k<no;k++){u64 v=getv(op2,opLim);u64 len=v>>1;
        need_limit(len<=max_bytes&&len<=max_bytes-curN);
        if(v&1){oplist.push_back({len,0,1});curN+=len;}
        else{i64 dq=getsv(op2,opLim);u64 q=curO+dq;oplist.push_back({len,q,0});all.push_back({q,len,curN});curO=q+len;curN+=len;}}
      ops+=ol[fi];
    }
    if(elf){u64 lastO=0;for(auto&o:all)if(o.q+o.len>lastO)lastO=o.q+o.len;
      tx.mkByq(all);if(lastO>4)tx.tailD=i64(tx.tr(lastO-4,lastO-4))-i64(lastO-4);
      memset(tx.aPos,0,sizeof tx.aPos);}
    vector<u8> outb;outb.reserve(n);
    u8 pb[8];
    for(auto&oo:oplist){
      u64 len=oo.len;
      need_limit(len<=max_bytes&&outb.size()<=max_bytes-len);
      if(oo.kind==1){need(len<=size_t(rEnd-rP));outb.insert(outb.end(),rP,rP+len);rP+=len;continue;}
      u64 q=oo.q;
      need(q<=old.size()&&len<=old.size()-q);
      if(elf){
        u64 np=outb.size();u64 i=0;int cat;
        while(i<len){int k=txPred(tx,all,np+i,q+i,len-i,pb,&cat);if(k<=0||k>(i64)(len-i))k=1;
          if((cat&7)==1){need(plP<plEnd);outb.push_back(pb[0]+plP[0]);plP++;i++;continue;}
          need(size_t(k)<=size_t(dEnd-dP));
          for(int j=0;j<k;j++){outb.push_back(pb[j]+dP[0]);dP++;}i+=k;}
      } else {
        need(len<=size_t(plEnd-plP));
        for(u64 i=0;i<len;i++){outb.push_back(old[q+i]+plP[0]);plP++;}
      }
    }
    write_confined(out_fd,rel,outb,written_total,max_bytes);
    fi++;
  }
  close(out_fd);
  return 0;
}
