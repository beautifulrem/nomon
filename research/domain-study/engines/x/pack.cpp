// pack OLDDIR NEWDIR PATCHFILE
#include <lzma.h>
#include <brotli/encode.h>
#include <vector>
#include <string>
#include <cstdio>
#include <cstdint>
#include <cstring>
#include <cerrno>
#include <dirent.h>
#include <sys/stat.h>
#include <algorithm>
using namespace std;
typedef uint8_t u8;typedef uint16_t u16; typedef uint32_t u32;typedef int32_t i32; typedef uint64_t u64; typedef int64_t i64;

static vector<u8> readfile(const string&p){FILE*f=fopen(p.c_str(),"rb");if(!f){fprintf(stderr,"open failed: %s\n",p.c_str());exit(1);}if(fseek(f,0,SEEK_END)!=0){fclose(f);exit(1);}long n=ftell(f);if(n<0||fseek(f,0,SEEK_SET)!=0){fclose(f);exit(1);}vector<u8>b((size_t)n);if(n>0&&fread(b.data(),1,(size_t)n,f)!=(size_t)n){fclose(f);exit(1);}if(fclose(f)!=0)exit(1);return b;}
static void putv(vector<u8>&o,u64 v){while(v>=128){o.push_back(u8(v)|128);v>>=7;}o.push_back(u8(v));}
static void putsv(vector<u8>&o,i64 v){putv(o,u64((v<<1)^(v>>63)));}
static void collect(const string&base,const string&rel,vector<string>&out){
  string p=rel.empty()?base:base+"/"+rel;
  DIR*d=opendir(p.c_str());
  if(!d){fprintf(stderr,"opendir failed: %s\n",p.c_str());exit(1);}
  for(;;){
    errno=0;
    dirent*e=readdir(d);
    if(!e){if(errno!=0){closedir(d);fprintf(stderr,"readdir failed: %s\n",p.c_str());exit(1);}break;}
    string n=e->d_name;if(n=="."||n=="..")continue;
    string r=rel.empty()?n:rel+"/"+n;string fp=base+"/"+r;
    struct stat st;
    if(stat(fp.c_str(),&st)!=0){closedir(d);fprintf(stderr,"stat failed: %s\n",fp.c_str());exit(1);}
    if(S_ISDIR(st.st_mode))collect(base,r,out);else out.push_back(r);
  }
  if(closedir(d)!=0){fprintf(stderr,"closedir failed: %s\n",p.c_str());exit(1);}
}
static vector<u8> brenc(const vector<u8>&in){
  vector<u8>out;out.resize(BrotliEncoderMaxCompressedSize(in.size())+1024);
  BrotliEncoderState*st=BrotliEncoderCreateInstance(nullptr,nullptr,nullptr);
  BrotliEncoderSetParameter(st,BROTLI_PARAM_QUALITY,11);
  BrotliEncoderSetParameter(st,BROTLI_PARAM_LGWIN,24);
  BrotliEncoderSetParameter(st,BROTLI_PARAM_SIZE_HINT,(uint32_t)in.size());
  const uint8_t*ip=in.data();size_t ia=in.size();
  uint8_t*op=out.data();size_t oa=out.size();
  if(!BrotliEncoderCompressStream(st,BROTLI_OPERATION_FINISH,&ia,&ip,&oa,&op,nullptr)||!BrotliEncoderIsFinished(st)){fprintf(stderr,"br fail\n");exit(1);}
  BrotliEncoderDestroyInstance(st);
  out.resize(out.size()-oa);return out;
}
static vector<u8> xzenc(const vector<u8>&in){
  vector<u8>out(lzma_stream_buffer_bound(in.size()));size_t pos=0;
  if(lzma_easy_buffer_encode(9|LZMA_PRESET_EXTREME,LZMA_CHECK_NONE,nullptr,in.data(),in.size(),out.data(),&pos,out.size())!=LZMA_OK){fprintf(stderr,"xz fail\n");exit(1);}
  out.resize(pos);return out;
}

#include "tx.h"
#include "rc.h"

struct Match{u64 p,q,l;};
struct FOp{u64 len;u8 kind;u64 q,np;};

int main(int argc,char**argv){
  if(argc<4)return 1;
  string A=argv[1],B=argv[2];
  struct stat stA,stB;
  if(stat(A.c_str(),&stA)!=0||!S_ISDIR(stA.st_mode)){fprintf(stderr,"old dir invalid: %s\n",A.c_str());return 1;}
  if(stat(B.c_str(),&stB)!=0||!S_ISDIR(stB.st_mode)){fprintf(stderr,"new dir invalid: %s\n",B.c_str());return 1;}
  vector<string> bfiles;collect(B,"",bfiles);sort(bfiles.begin(),bfiles.end());
  vector<u8> hdr,ops,diffs,raws,plains;RC rc;CM cm;rc.outp=&diffs;u8 gprev=0;u64 residIn=0;vector<u8>*rr=getenv("DUMP")?new vector<u8>[16]:0;
  for(auto&rel:bfiles){
    vector<u8> nb=readfile(B+"/"+rel);
    vector<u8> ob;{struct stat st;if(stat((A+"/"+rel).c_str(),&st)==0&&!S_ISDIR(st.st_mode))ob=readfile(A+"/"+rel);}
    putv(hdr,rel.size());hdr.insert(hdr.end(),rel.begin(),rel.end());
    if(ob==nb){hdr.push_back(0);continue;}
    hdr.push_back(1);
    const u8*O=ob.data();u64 m=ob.size();const u8*N=nb.data();u64 n=nb.size();
    const u32 EMPTY=0xFFFFFFFFu;
    vector<u32>head,next;
    if(m>=8){head.assign(1u<<25,EMPTY);next.assign(m-7,0);
      for(u64 i=0;i+8<=m;i++){u64 x;memcpy(&x,O+i,8);x*=0x9E3779B97F4A7C15ull;u32 h=u32(x>>32)&((1u<<25)-1);next[i]=head[h];head[h]=u32(i);}}
    vector<Match>ms;
    u64 p=0,misses=0,peN0=0,peO0=0;
    auto mlen=[&](u64 c,u64 np)->u64{
      if(c>=m||np>=n)return 0;
      u64 maxl=(m-c<n-np?m-c:n-np),l=0;
      while(l+8<=maxl){u64 a,b2;memcpy(&a,O+c+l,8);memcpy(&b2,N+np+l,8);if(a!=b2)break;l+=8;}
      while(l<maxl&&O[c+l]==N[np+l])l++;
      return l;
    };
    while(p+8<=n){
      i64 c0=i64(peO0)+(i64(p)-i64(peN0));
      u64 bl=0,bq=0;
      if(c0>=0&&u64(c0)+8<=m){u64 l=mlen(u64(c0),p);if(l>=8){bl=l;bq=u64(c0);}}
      if(bl<8){
        u64 x;memcpy(&x,N+p,8);x*=0x9E3779B97F4A7C15ull;u32 h=u32(x>>32)&((1u<<25)-1);
        u32 c=m>=8?head[h]:EMPTY;int depth=0;
        i64 exp=i64(p)+(i64(peO0)-i64(peN0));
        u64 nl=0,nq=0;i64 nd=INT64_MAX;
        while(c!=EMPTY&&depth<48){
          u64 l=mlen(c,p);
          i64 d=c>i64(exp)?i64(c)-exp:exp-i64(c);
          if(l>=8&&d<nd){nd=d;nl=l;nq=c;}
          if(l>bl){bl=l;bq=c;}
          c=next[c];depth++;
        }
        if(nl>=8&&nl+16>=bl){bl=nl;bq=nq;}
      }
      if(bl>=8){ms.push_back({p,bq,bl});p+=bl;misses=0;peN0=p;peO0=bq+bl;}
      else{u64 st=1+(misses>>3);p+=st<32?st:32;misses++;}
    }
    vector<FOp> fops;
    u64 curO=0;
    u64 diffBase=diffs.size(),rawBase=raws.size(),opsBase=ops.size(),plBase=plains.size();
    auto emitDiff=[&](u64 np,u64 q,u64 len){
      if(len==0)return;
      if(!fops.empty()&&fops.back().kind==0&&q==curO)fops.back().len+=len;
      else fops.push_back({len,0,q,np});
      curO=q+len;
    };
    auto emitRaw=[&](u64 np,u64 len){
      if(len==0)return;
      fops.push_back({len,1,0,np});
      for(u64 i=0;i<len;i++)raws.push_back(N[np+i]);
    };
    auto score=[&](u64 np,u64 oq,u64 len)->u64{
      u64 g=0;for(u64 i=0;i<len;i++){u8 d=N[np+i]-O[oq+i];if(d==0||d<=8||d>=248)g++;}return g;
    };
    if(ms.empty()){emitRaw(0,n);}
    else{
      if(ms[0].p>0)emitRaw(0,ms[0].p);
      u64 rs=ms[0].p,qs=ms[0].q,re=ms[0].p+ms[0].l;
      auto closeAt=[&](u64 npEnd){u64 L=npEnd-rs;u64 cap=(qs<m?m-qs:0);
        if(L<=cap)emitDiff(rs,qs,L);else{emitDiff(rs,qs,cap);emitRaw(rs+cap,L-cap);}};
      size_t i=1;
      while(i<ms.size()){
        auto&mt=ms[i];
        i64 expect=i64(qs)+(i64(mt.p)-i64(rs));
        if(i64(mt.q)==expect){re=mt.p+mt.l;i++;continue;}
        u64 lim=mt.p+8192;size_t j=i+1;bool ret=false;
        while(j<ms.size()&&ms[j].p<lim){
          if(i64(ms[j].q)==i64(qs)+(i64(ms[j].p)-i64(rs))){ret=true;break;}
          j++;
        }
        if(ret){re=ms[j].p+ms[j].l;i=j+1;continue;}
        u64 gapN=mt.p-re;
        u64 contQ=qs+(re-rs);
        if(gapN>64){
          u64 L=(contQ<m&&gapN<m-contQ)?gapN:(contQ<m?m-contQ:0);
          u64 sc=L?score(re,contQ,L):0;
          if(sc*4<L){closeAt(re);emitRaw(re,gapN);rs=mt.p;qs=mt.q;re=mt.p+mt.l;i++;continue;}
        }
        closeAt(mt.p);rs=mt.p;qs=mt.q;re=mt.p+mt.l;i++;
      }
      closeAt(n);
    }
    // transform context
    Tx tx;tx.O=O;tx.m=m;
    bool elf=parseElf(tx,O,m);
    vector<u8> fh;
    if(elf){
      vector<Seg>ns=parseNewElf(tx,N,n);
      tx.nsg=ns;
      putv(fh,ns.size());for(auto&s:ns){putv(fh,s.o0);putv(fh,s.o1-s.o0);putsv(fh,s.d);}
      putv(fh,tx.strN);putv(fh,tx.dynN);
      vector<XOp>all;u64 lastO=0;
      for(auto&o:fops)if(o.kind==0){all.push_back({o.q,o.len,o.np});if(o.q+o.len>lastO)lastO=o.q+o.len;}
      tx.mkByq(all);if(lastO>4){u64 t=tx.tr(lastO-4,lastO-4);tx.tailD=i64(t)-i64(lastO-4);}
      memset(tx.aPos,0,sizeof tx.aPos);
      u8 pb[8];int cat;
      for(auto&o:fops){
        if(o.kind!=0)continue;
        u64 i=0;
        while(i<o.len){
          int k=txPred(tx,all,o.np+i,o.q+i,o.len-i,pb,&cat);
          if(k<=0||k>(i64)(o.len-i))k=1;
          if((cat&7)==1){plains.push_back(u8(N[o.np+i]-pb[0]));residIn++;if(rr)rr[cat>>3].push_back(u8(N[o.np+i]-pb[0]));i++;continue;}
          for(int j=0;j<k;j++){int rv=N[o.np+i+j]-pb[j];diffs.push_back(u8(rv));residIn++;
            if(rr)rr[8+(cat&7)].push_back(u8(rv));}
          i+=k;
        }
      }
    } else {
      for(auto&o:fops){
        if(o.kind!=0)continue;
        for(u64 i=0;i<o.len;i++){plains.push_back(N[o.np+i]-O[o.q+i]);residIn++;}
      }
    }
    u64 nops=0,prevO=0;
    for(auto&o:fops){putv(ops,(o.len<<1)|o.kind);if(o.kind==0)putsv(ops,i64(o.q)-i64(prevO)),prevO=o.q+o.len;nops++;}
    putv(hdr,elf?1:0);
    if(elf){putv(hdr,fh.size());hdr.insert(hdr.end(),fh.begin(),fh.end());}
    putv(hdr,n);putv(hdr,nops);putv(hdr,diffs.size()-diffBase);putv(hdr,raws.size()-rawBase);putv(hdr,ops.size()-opsBase);putv(hdr,plains.size()-plBase);
    fprintf(stderr,"%-50s n=%llu elf=%d ops=%llu resid=%llu raw=%llu\n",rel.c_str(),(u64)n,elf?1:0,(u64)nops,(u64)(diffs.size()-diffBase),(u64)(raws.size()-rawBase));
  }
  vector<u8> streamA;
  putv(streamA,hdr.size());streamA.insert(streamA.end(),hdr.begin(),hdr.end());
  putv(streamA,ops.size());streamA.insert(streamA.end(),ops.begin(),ops.end());
  if(getenv("DUMP")){FILE*d=fopen("diffs.bin","wb");fwrite(diffs.data(),1,diffs.size(),d);fclose(d);FILE*r=fopen("raws.bin","wb");fwrite(raws.data(),1,raws.size(),r);fclose(r);FILE*o=fopen("ops.bin","wb");fwrite(streamA.data(),1,streamA.size(),o);fclose(o);}
  rc.encFin();if(rr)for(int k=0;k<16;k++){char nm[32];sprintf(nm,"pl_%02d.bin",k);FILE*d=fopen(nm,"wb");fwrite(rr[k].data(),1,rr[k].size(),d);fclose(d);}
  if(getenv("DUMP")){FILE*d=fopen("cm.bin","wb");fwrite(diffs.data(),1,diffs.size(),d);fclose(d);}

  if(getenv("SKIPXZ"))return 0;
  vector<u8> xa=xzenc(streamA),xd=xzenc(diffs),xr=xzenc(raws);
  FILE*f=fopen(argv[3],"wb");
  if(!f)return 1;
  auto w64=[&](u64 v){if(fwrite(&v,8,1,f)!=1){fclose(f);exit(1);}};
  auto wbuf=[&](const vector<u8>&v){if(!v.empty()&&fwrite(v.data(),1,v.size(),f)!=v.size()){fclose(f);exit(1);}};
  w64(xa.size());w64(streamA.size());wbuf(xa);
  w64(xd.size());w64(diffs.size());wbuf(xd);
  w64(xr.size());w64(raws.size());wbuf(xr);
  vector<u8> xp=xzenc(plains);w64(xp.size());w64(plains.size());wbuf(xp);
  if(fclose(f)!=0)return 1;
  fprintf(stderr,"xa=%zu xd=%zu xr=%zu xp=%zu total=%zu residIn=%llu\n",xa.size(),xd.size(),xr.size(),xp.size(),xa.size()+xd.size()+xr.size()+xp.size()+64,residIn);
  for(int c=0;c<8;c++)if(cm.cnt[c])fprintf(stderr,"cat%d cnt=%llu cost=%.0f bytes=%.0f\n",c,cm.cnt[c],cm.cost[c],cm.cost[c]/8);
  return 0;
}
