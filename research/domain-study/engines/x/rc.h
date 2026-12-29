// WNC arithmetic coder (bit i/o packed MSB-first) + bitwise context models
// identical semantics in pack/unpack
struct RC{
  u64 low=0,high=0xFFFFFFFFu;u64 pend=0;
  vector<u8>*outp=0;int acc=0,nbits=0;
  void putb(int b){acc=(acc<<1)|b;nbits++;if(nbits==8){outp->push_back(u8(acc));acc=0;nbits=0;}}
  void emitb(int b){putb(b);while(pend){putb(b^1);pend--;}}
  void enc(u32 P,int b){u64 r=high-low+1;
    u64 mid=low+((r*P)>>15)-1;
    if(b==0)high=mid;else low=mid+1;
    for(;;){
      if(high<0x80000000u)emitb(0);
      else if(low>=0x80000000u){emitb(1);low-=0x80000000u;high-=0x80000000u;}
      else if(low>=0x40000000u&&high<0xC0000000u){pend++;low-=0x40000000u;high-=0x40000000u;}
      else break;
      low<<=1;high=(high<<1)|1;}
  }
  void encFin(){pend++;if(low<0x40000000u)emitb(0);else emitb(1);
    while(nbits)putb(0);}
  const u8*in=0;size_t ipos=0,ilen=0;u64 code=0;int dacc=0,dnb=0;
  int getb(){if(dnb==0){dacc=ipos<ilen?in[ipos++]:0;dnb=8;}dnb--;return (dacc>>dnb)&1;}
  void decInit(const u8*p,size_t n){in=p;ilen=n;ipos=0;dnb=0;
    low=0;high=0xFFFFFFFFu;code=0;
    for(int i=0;i<32;i++)code=(code<<1)|getb();}
  int dec(u32 P){u64 r=high-low+1;
    u64 mid=low+((r*P)>>15)-1;int b;
    if(code<=mid){b=0;high=mid;}else{b=1;low=mid+1;}
    for(;;){
      if(high<0x80000000u){}
      else if(low>=0x80000000u){code-=0x80000000u;low-=0x80000000u;high-=0x80000000u;}
      else if(low>=0x40000000u&&high<0xC0000000u){code-=0x40000000u;low-=0x40000000u;high-=0x40000000u;}
      else break;
      code=(code<<1)|getb();low<<=1;high=(high<<1)|1;}
    return b;}
};
#include <cmath>
static int ST[32769];static u16 SQ[8193];static bool _mi=0;
static void mixInit(){if(_mi)return;_mi=1;
  for(int i=1;i<=32768;i++){double p=i/32768.0;int v=int(512.0*log(p/(1.0-p)));if(v<-4096)v=-4096;if(v>4096)v=4096;ST[i]=v;}
  for(int i=0;i<=8192;i++){double s=(i-4096)/512.0;double q=32768.0/(1.0+exp(-s));if(q<1)q=1;if(q>32767)q=32767;SQ[i]=(u16)q;}}
struct CM{
  vector<u32> t1,t2,t3;double cost[8];u64 cnt[8];
  CM(){mixInit();t1.assign(512*256,16384);t2.assign(256*256,16384);t3.assign(256*256,16384);memset(cost,0,sizeof cost);memset(cnt,0,sizeof cnt);}
  static void upd(u32&p,int b){if(b)p-=p>>4;else p+=(32768-p)>>4;}
  void encByte(RC&r,int cat,int j,int pred,u8&pr,int res){
    int n=1;
    for(int k=7;k>=0;k--){int b=(res>>k)&1;
      u32&p1=t1[(cat*8+j)*256+n];u32&p2=t2[pred*256+n];u32&p3=t3[pr*256+n];
      int s=(ST[p1]+ST[p2]+ST[p3])/3;if(s>4095)s=4095;if(s<-4095)s=-4095;
      u32 pm=SQ[s+4096];
      cost[cat&7]+=b?-log2(1.0-pm/32768.0):-log2(pm/32768.0);
      r.enc(pm,b);
      upd(p1,b);upd(p2,b);upd(p3,b);
      n=n*2+b;}
    cnt[cat&7]++;pr=u8(res);}
  int decByte(RC&r,int cat,int j,int pred,u8&pr){
    int n=1,res=0;
    for(int k=7;k>=0;k--){
      u32&p1=t1[(cat*8+j)*256+n];u32&p2=t2[pred*256+n];u32&p3=t3[pr*256+n];
      int s=(ST[p1]+ST[p2]+ST[p3])/3;if(s>4095)s=4095;if(s<-4095)s=-4095;
      u32 pm=SQ[s+4096];
      int b=r.dec(pm);res|=b<<k;
      upd(p1,b);upd(p2,b);upd(p3,b);
      n=n*2+b;}
    pr=u8(res);return res;}
};
