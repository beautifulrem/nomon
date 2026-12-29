// shared transform block (identical in pack/unpack)
static u32 ru32(const u8*p){u32 v;memcpy(&v,p,4);return v;}
static u64 ru64(const u8*p){u64 v;memcpy(&v,p,8);return v;}
static i64 sxt(u64 v,int b){return (i64(v)<<(64-b))>>(64-b);}
struct Seg{u64 o0,o1;i64 d;};
struct Sec{u64 o0,o1,va,fl;int k;};
struct XOp{u64 q,len,np;};
struct Tx{
  const u8*O;u64 m;vector<Seg>osg,nsg;vector<Sec>sec;
  u64 vmaxo=0,strO=0,strN=0,dynO=0,dynN=0,symO=0,dsymO=0;i64 tailD=0;
  u64 aOld[32],aNew[32];u32 aPos[32];int seci=-1;
  u64 va2off(u64 va)const{for(auto&s:osg){u64 lo=u64(i64(s.o0)+s.d),hi=u64(i64(s.o1)+s.d);if(va>=lo&&va<hi)return u64(i64(va)-s.d);}return ~0ull;}
  u64 o2vN(u64 o)const{for(auto&s:nsg)if(o>=s.o0&&o<s.o1)return u64(i64(o)+s.d);return o;}
  u64 o2vO(u64 o)const{for(auto&s:osg)if(o>=s.o0&&o<s.o1)return u64(i64(o)+s.d);return o;}
  int secAt(u64 o){if(seci>=0&&o>=sec[seci].o0&&o<sec[seci].o1)return seci;
    for(size_t i=0;i<sec.size();i++)if(o>=sec[i].o0&&o<sec[i].o1){seci=(int)i;return (int)i;}return -1;}
  // ops sorted by q once; build with mkByq
  vector<XOp>byq;
  void mkByq(const vector<XOp>&ops){byq=ops;sort(byq.begin(),byq.end(),[](const XOp&a,const XOp&b){return a.q<b.q||(a.q==b.q&&a.np<b.np);});}
  // translate covered old offset -> new offset; ~0ull if uncovered
  u64 tr(u64 t,u64 site)const{
    if(byq.empty())return ~0ull;
    size_t lo=0,hi=byq.size();
    while(lo<hi){size_t m2=(lo+hi)/2;if(byq[m2].q<=t)lo=m2+1;else hi=m2;}
    u64 best=~0ull,bd=~0ull;
    for(size_t j=lo;j>0;j--){const XOp&o=byq[j-1];if(t>=o.q&&t<o.q+o.len){u64 np=o.np+t-o.q;u64 dd=np>site?np-site:site-np;if(dd<bd){bd=dd;best=np;}}else if(o.q+o.len<=t&&j<lo-16)break;}
    return best;}
  // old va -> predicted new va; ~0ull if no prediction possible
  u64 trVa(u64 va,u64 site)const{u64 o=va2off(va);
    if(o==~0ull)return va<vmaxo?u64(i64(va)+tailD):~0ull;
    return o2vN(tr(o,site));}
};
static bool rangeOk(u64 off,u64 sz,u64 n){return off<=n&&sz<=n-off;}
static bool secNameEq(const u8*d,u64 stroff,u64 strsz,u32 nm,const char*want){
  if(nm>=strsz)return false;
  size_t maxl=size_t(strsz-nm),wl=strlen(want);
  if(wl>maxl)return false;
  const char*s=(const char*)(d+stroff+nm);
  return memcmp(s,want,wl)==0&&(wl==maxl||s[wl]==0);
}
static bool parseElf(Tx&tx,const u8*d,u64 n){
  if(n<64||d[0]!=0x7f||d[1]!='E'||d[2]!='L'||d[3]!='F'||d[4]!=2||d[5]!=1)return false;
  u64 phoff=ru64(d+32);u16 phes=ru32(d+54)&0xffff,phnum=ru32(d+56)&0xffff;
  if(phnum&&(phes<56||!rangeOk(phoff,u64(phnum)*phes,n)))return false;
  for(int i=0;i<phnum;i++){const u8*p=d+phoff+u64(i)*phes;
    if(ru32(p)==1){u64 off=ru64(p+8),va=ru64(p+16),fsz=ru64(p+32),msz=ru64(p+40);
      if(!rangeOk(off,fsz,n))return false;
      tx.osg.push_back({off,off+fsz,i64(va)-i64(off)});
      if(va<=UINT64_MAX-msz&&va+msz>tx.vmaxo)tx.vmaxo=va+msz;}}
  u64 shoff=ru64(d+40);u16 shes=ru32(d+58)&0xffff,shnum=ru32(d+60)&0xffff,shstr=ru32(d+62)&0xffff;
  if(!shoff||!shnum)return true;
  if(shes<64||!rangeOk(shoff,u64(shnum)*shes,n))return false;
  vector<u32>nm(shnum);
  for(int i=0;i<shnum;i++){const u8*s=d+shoff+u64(i)*shes;Sec c;c.o0=ru64(s+24);u64 ssz=ru64(s+32);if(ssz>UINT64_MAX-c.o0)return false;c.o1=c.o0+ssz;c.va=ru64(s+16);c.fl=ru64(s+8);c.k=0;nm[i]=ru32(s);tx.sec.push_back(c);}
  if(shstr>=shnum)return true;
  u64 stroff=tx.sec[shstr].o0,strsz=tx.sec[shstr].o1-tx.sec[shstr].o0;
  if(!rangeOk(stroff,strsz,n))return false;
  for(size_t i=0;i<tx.sec.size();i++){Sec&c=tx.sec[i];
    auto eq=[&](const char*w){return secNameEq(d,stroff,strsz,nm[i],w);};
    if(c.fl&4)c.k=1;
    else if(eq(".data.rel.ro")||eq(".data")||eq(".got")||eq(".got.plt")||eq(".init_array")||eq(".fini_array")||eq(".dynamic")||eq(".rela.dyn")||eq(".rela.plt"))c.k=2;
    else if(eq(".symtab")){c.k=3;tx.symO=c.o0;}
    else if(eq(".eh_frame_hdr"))c.k=6;
    else if(eq(".eh_frame")||eq(".gcc_except_table"))c.k=5;
    else if(eq(".dynsym")){c.k=4;tx.dsymO=c.o0;}
    else if(eq(".strtab"))tx.strO=c.o0;
    else if(eq(".dynstr"))tx.dynO=c.o0;}
  return true;
}
static vector<Seg> parseNewElf(Tx&tx,const u8*N,u64 n){
  vector<Seg>ns;
  if(n<64||N[0]!=0x7f||N[1]!='E'||N[2]!='L'||N[3]!='F'||N[4]!=2||N[5]!=1)return ns;
  u64 phoff=ru64(N+32);u16 phes=ru32(N+54)&0xffff,phnum=ru32(N+56)&0xffff;
  if(phnum&&phes>=56&&rangeOk(phoff,u64(phnum)*phes,n)){
    for(int i=0;i<phnum;i++){const u8*pp=N+phoff+u64(i)*phes;
      if(ru32(pp)==1){u64 off=ru64(pp+8),va=ru64(pp+16),fsz=ru64(pp+32);if(rangeOk(off,fsz,n))ns.push_back({off,off+fsz,i64(va)-i64(off)});}}
  }
  u64 shoff=ru64(N+40);u16 shes=ru32(N+58)&0xffff,shnum=ru32(N+60)&0xffff,shstr=ru32(N+62)&0xffff;
  if(shoff&&shnum&&shes>=64&&shstr<shnum&&rangeOk(shoff,u64(shnum)*shes,n)){
    u64 stroff=ru64(N+shoff+u64(shstr)*shes+24),strsz=ru64(N+shoff+u64(shstr)*shes+32);
    if(rangeOk(stroff,strsz,n)){
      for(int i=0;i<shnum;i++){const u8*s=N+shoff+u64(i)*shes;u32 nm=ru32(s);
        if(secNameEq(N,stroff,strsz,nm,".strtab"))tx.strN=ru64(s+24);
        else if(secNameEq(N,stroff,strsz,nm,".dynstr"))tx.dynN=ru64(s+24);}}
  }
  return ns;
}
static int predInstr(Tx&tx,const vector<XOp>&ops,u32 w,u64 vaq,u64 vap,u64 p,u8*out){
  u64 Told,Tpred;u32 nw;i64 imm;

  if((w&0x9F000000)==0x90000000){
    imm=sxt(((w>>29)&3)|((w>>3)&0x1FFFFC),21);Told=(vaq&~0xFFFu)+u64(imm<<12);
    Tpred=tx.trVa(Told,p);if(Tpred==~0ull)return 0;i64 ni=(i64(Tpred)-i64(vap&~0xFFFu))>>12;
    nw=(w&~0x60000000u&~0x00FFFFE0u)|((u32(ni&3))<<29)|((u32(ni>>2)&0x7FFFF)<<5);
    int rd=w&31;tx.aOld[rd]=Told;tx.aNew[rd]=Tpred;tx.aPos[rd]=u32(p)+1;goto out4;}
  if((w&0x9F000000)==0x10000000){
    imm=sxt(((w>>29)&3)|((w>>3)&0x1FFFFC),21);Told=vaq+imm;
    Tpred=tx.trVa(Told,p);if(Tpred==~0ull)return 0;i64 ni=i64(Tpred)-i64(vap);
    nw=(w&~0x60000000u&~0x00FFFFE0u)|((u32(ni&3))<<29)|((u32(ni>>2)&0x7FFFF)<<5);goto out4;}
  if((w&0xFC000000)==0x14000000||(w&0xFC000000)==0x94000000){
    Told=vaq+u64(sxt(w&0x3FFFFFF,26)<<2);
    Tpred=tx.trVa(Told,p);if(Tpred==~0ull)return 0;i64 ni=(i64(Tpred)-i64(vap))>>2;
    nw=(w&0xFC000000)|(u32(ni)&0x3FFFFFF);goto out4;}
  if((w&0xFF000010)==0x54000000||(w&0x7E000000)==0x34000000){
    Told=vaq+u64(sxt((w>>5)&0x7FFFF,19)<<2);
    Tpred=tx.trVa(Told,p);if(Tpred==~0ull)return 0;i64 ni=(i64(Tpred)-i64(vap))>>2;
    nw=(w&~0xFFFFE0u)|((u32(ni)&0x7FFFF)<<5);goto out4;}
  if((w&0x7E000000)==0x36000000){
    Told=vaq+u64(sxt((w>>5)&0x3FFF,14)<<2);
    Tpred=tx.trVa(Told,p);if(Tpred==~0ull)return 0;i64 ni=(i64(Tpred)-i64(vap))>>2;
    nw=(w&~0x7FFFE0u)|((u32(ni)&0x3FFF)<<5);goto out4;}
  if((w&0x3B000000)==0x18000000){
    Told=vaq+u64(sxt((w>>5)&0x7FFFF,19)<<2);
    Tpred=tx.trVa(Told,p);if(Tpred==~0ull)return 0;i64 ni=(i64(Tpred)-i64(vap))>>2;
    nw=(w&~0xFFFFE0u)|((u32(ni)&0x7FFFF)<<5);goto out4;}
  if((w&0x1F000000)==0x11000000){
    if((w>>22)&1)return 0;int rn=(w>>5)&31;
    if(tx.aPos[rn]&&p-(tx.aPos[rn]-1)<=128){
      bool sub=(w>>30)&1;i64 a=sub?i64(tx.aOld[rn])-i64((w>>10)&0xFFF):i64(tx.aOld[rn])+i64((w>>10)&0xFFF);
      u64 ap=tx.trVa(u64(a),p);if(ap==~0ull)return 0;i64 ni=sub?i64(tx.aNew[rn])-i64(ap):i64(ap)-i64(tx.aNew[rn]);
      if(ni>=0&&ni<4096){nw=(w&~0x3FFC00u)|((u32(ni)&0xFFF)<<10);goto out4;}}
    return 0;}
  if((w&0x3B000000)==0x39000000){
    int sz=w>>30,rn=(w>>5)&31;
    if(tx.aPos[rn]&&p-(tx.aPos[rn]-1)<=128){
      i64 a=i64(tx.aOld[rn])+i64(((w>>10)&0xFFF)<<sz);
      u64 ap=tx.trVa(u64(a),p);if(ap==~0ull)return 0;i64 df=i64(ap)-i64(tx.aNew[rn]);
      if(df>=0&&(df&((1<<sz)-1))==0&&(df>>sz)<4096){nw=(w&~0x3FFC00u)|(u32(df>>sz)<<10);goto out4;}}
    return 0;}
  return 0;
out4: out[0]=nw;out[1]=nw>>8;out[2]=nw>>16;out[3]=nw>>24;return 4;
}
static int txPred(Tx&tx,const vector<XOp>&ops,u64 p,u64 q,u64 rem,u8*out,int*cat=0){
  int si=tx.secAt(q);int sk=si<0?0:tx.sec[si].k;
  if(sk==3||sk==4){u64 base=sk==3?tx.symO:tx.dsymO;u64 r=(q-base)%24;
    if(r==0&&rem>=4&&q+4<=tx.m){u64 v=ru32(tx.O+q);u64 to=(sk==3?tx.strO:tx.dynO)+v;
      u64 tp=tx.tr(to,p);if(tp!=~0ull){u64 sN=sk==3?tx.strN:tx.dynN;u64 nv=tp>=sN?tp-sN:v;
        for(int i=0;i<4;i++)out[i]=nv>>(8*i);if(cat)*cat=5+8*sk;return 4;}}
    if(r==8&&p%8==0&&rem>=8&&q+8<=tx.m){u64 v=ru64(tx.O+q);
      if(v>=0x1000&&v<tx.vmaxo){u64 pv=tx.trVa(v,p);if(pv!=~0ull){for(int i=0;i<8;i++)out[i]=pv>>(8*i);if(cat)*cat=6+8*sk;return 8;}}}}
  if(p%8==0&&rem>=8&&q+8<=tx.m&&(sk==1||sk==2)){
    u64 v=ru64(tx.O+q);
    if(v>=0x1000&&v<tx.vmaxo){u64 pv=tx.trVa(v,p);if(pv!=~0ull){for(int i=0;i<8;i++)out[i]=pv>>(8*i);if(cat)*cat=4+8*sk;return 8;}}}
  if(p%4==0&&rem>=4&&q+4<=tx.m){
    u32 w=ru32(tx.O+q);
    if(sk==1){int k=predInstr(tx,ops,w,tx.o2vO(q),tx.o2vN(p),p,out);if(k){if(cat)*cat=2+8*sk;return k;}
      (void)w;}}

  out[0]=tx.O[q];if(cat)*cat=1+8*sk;return 1;
}
