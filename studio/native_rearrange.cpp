// Adapted from SqeRep2D2 runTrapArray. Windows x64, existing Spectrum handle.
// The worker owns the handle until return. Host always aborts, resets and verifies.
#include <windows.h>
#include <stdint.h>
using U=uint32_t;
using I=int32_t;
using L=int64_t;
using Put=U(*)(void*,I,I);
using Put64=U(*)(void*,I,L);
using Get=U(*)(void*,I,I*);
using Dma=U(*)(void*,U,U,U,void*,uint64_t,uint64_t);
using Event=int(*)(int,void**,I*);
struct Task {
    void* h; Put put; Put64 put64; Get get; Dma dma; Event event;
    void* data; I frames,width,channels,mask,rate,level,repeat,span[4],reg;
    U rc;
};
constexpr I CMD=100, STEP=340000;
constexpr L entry(int segment,int next){return (1LL<<32)|(L(next)<<16)|segment;}
constexpr L arm=entry(0,1)|(0x40000000LL<<32);
struct End {int code;};
struct Runner {
    Task& t;
    void check(I reg,U rc){
        if(rc){t.reg=reg;t.rc=rc;throw End{1};}
    }
    void put(I reg,I v){check(reg,t.put(t.h,reg,v));}
    void wide(I reg,L v){check(reg,t.put64(t.h,reg,v));}
    I get(I reg){I v=0;check(reg,t.get(t.h,reg,&v));return v;}
    void verify(I reg,I v){if(get(reg)!=v){t.reg=reg;throw End{2};}}
    int signal(int id,void** p=nullptr,I* n=nullptr){
        int r=t.event(id,p,n);
        if(r<0)throw End{0};
        return r;
    }
    void transfer(int segment,void* p,I n){
        if(!p||n<192||n%32)throw End{3};
        put(349920,segment);wide(349940,n);
        check(349920,t.dma(t.h,1000,0,0,p,0,uint64_t(n)*t.width*2));
        put(CMD,65536|131072);
    }
    int pos(){
        I status=get(110);
        if((status&0xc04)||!(status&2))throw End{4};
        int s=get(349950)&65535;
        if(s>(t.repeat?1:2))throw End{4};
        return s;
    }
    void run(){
        signal(0);
        put(CMD,1);put(295130,5000);put(20200,1);put(20000,t.rate);put(20110,0);
        put(11000,t.channels);put(9500,262144);put(349910,t.repeat?2:4);put(349930,0);
        // M4i.6622 external positive edge, high impedance, DC coupling.
        put(40510,1);put(40110,0);put(40410,2);put(40430,0);
        put(40460,0);put(40461,0);put(40480,0);put(40481,0);
        put(42320,t.level);put(42330,800);put(40120,0);
        put(600200,1); // X0 async input. Leave unrelated X1 untouched.
        for(int i=0;i<4;++i){
            put(30010+100*i,t.span[i]);put(30091+100*i,(t.mask>>i)&1);put(206020+i,16);
        }
        verify(11000,t.channels);verify(11001,t.width);verify(1120,2);
        verify(9500,262144);verify(20000,t.rate);verify(349910,t.repeat?2:4);verify(349930,0);
        verify(40510,1);verify(40110,0);verify(40410,2);verify(40430,0);
        verify(42320,t.level);verify(42330,800);verify(40120,0);verify(600200,1);
        for(int i=0;i<4;++i){verify(30010+100*i,t.span[i]);verify(30091+100*i,(t.mask>>i)&1);}
        signal(1);
        transfer(0,t.data,t.frames);
        wide(STEP,arm);wide(STEP+1,entry(0,0));
        if(!t.repeat)wide(STEP+2,entry(0,2));
        signal(2);
        put(CMD,4|8);put(CMD,16);
        ULONGLONG deadline=GetTickCount64()+1000;
        while(!(get(110)&2)||pos()!=0){
            signal(0);if(GetTickCount64()>deadline)throw End{5};Sleep(1);
        }
        signal(3);
        bool high=false,published=false,seen=false,terminal=false;
        ULONGLONG tick=0;
        for(;;){
            auto now=GetTickCount64();
            if(now!=tick){signal(0);tick=now;}
            int s=pos();
            if(published&&s==1&&!seen){seen=true;signal(6);}
            if(seen&&s==0){seen=false;signal(7);}
            if(!t.repeat&&published){
                if(s==2&&!terminal){terminal=true;signal(8);}
                if(terminal&&s!=2)throw End{4};
                Sleep(0);continue;
            }
            bool x=(get(47220)&1)!=0;
            if(x&&!high){
                if(s!=0)throw End{6};
                void* p=nullptr;I n=0;
                if(signal(4,&p,&n)>0){
                    wide(STEP+1,entry(0,0));published=false;
                }else{
                    signal(0);
                    if(pos()!=0)throw End{6};
                    transfer(1,p,n);
                    wide(STEP+1,entry(1,t.repeat?0:2));
                    published=true;signal(5);
                }
            }
            if(!x&&high)signal(9);
            high=x;Sleep(0);
        }
    }
};
extern "C" __declspec(dllexport) int runTrapArrayV1(Task* t){
    if(!t||!t->h||!t->get||!t->put||!t->put64||!t->dma||!t->event)return 3;
    try{Runner{*t}.run();}catch(End e){return e.code;}catch(...){return 7;}
}
