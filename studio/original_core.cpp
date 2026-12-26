#define NOMINMAX
#include <windows.h>
#include <immintrin.h>
#include <string>
#include <vector>
#include <atomic>
#include <cstring>
#include "common/spcm_lib_card.h"
#include "common/ostools/spcm_oswrap.h"
#include "common/ostools/spcm_ostools.h"
using namespace std;
using U=uint32;
using I=int32;
using L=int64;
using Assemble=int(*)(int16*,int16*,const int16*,const float*,const int16*,const double*,const int*,double*,int,int,int,int,int,int,int,double,double,int);
struct Buffer{void* data;I frames;};
struct Leg{I move,hold;};
// One native producer, one Python-side reader. No allocation or waits on publication.
struct Timing { LARGE_INTEGER hz,begin,planned,generated,dmaStart,dmaDone,end; };
struct Report { Timing timing; int code,dest[25]; char bits[26]; };
struct Stream {
    static constexpr unsigned capacity=4096;
    atomic<unsigned> halt{0},head{0},tail{0},lost{0};
    Report entries[capacity]{};
};
static_assert(atomic<unsigned>::is_always_lock_free);
extern "C" __declspec(dllexport) Stream* streamOpen(int size){
    if(size!=sizeof(Report))return nullptr;
    try{return new Stream;}catch(...){return nullptr;}
}
extern "C" __declspec(dllexport) void streamClose(Stream* s){delete s;}
extern "C" __declspec(dllexport) void streamStop(Stream* s){s->halt.store(1);}
extern "C" __declspec(dllexport) unsigned streamLost(Stream* s){return s->lost.load();}
extern "C" __declspec(dllexport) int streamRead(Stream* s,Report* out){
    auto pos=s->tail.load(memory_order_relaxed);
    if(pos==s->head.load(memory_order_acquire))return 0;
    *out=s->entries[pos%Stream::capacity];
    s->tail.store(pos+1,memory_order_release);
    return 1;
}
struct Task{
    void* h;
    U (*set)(void*,I,I);
    U (*wide)(void*,I,L);
    U (*get)(void*,I,I*);
    U (*get64)(void*,I,L*);
    U (*dma)(void*,U,U,U,void*,uint64,uint64);
    U (*err)(void*,I*,I*,char*);
    Stream* stream;
    Assemble assemble;
    const int16 *data,*moves;
    const float *basis;
    const double *rotation;
    const wchar_t *name;
    double unit,drive,ms;
    U offset;
    I index,rate,span[2],period,g,m,r,cycle,frames,count,start,automatic,repeat;
    int target[25],dest[25],reg;
    U rc;
    char bits[26];
    Buffer* buffers; Leg* route;
    I segments,legs,dynamic,maxseg,jump;
};
#ifdef SELECT_OPT
// Bins are supplied once before starting the task. No allocations, Python
// calls, or driver reads in the per-frame selector.
static thread_local const L* weights;
static thread_local bool bottleneck;
static unsigned chooseSites(const int* src,int loaded,const int* dst,int n){
    // Minimize the largest distance, then the sum under that bound.
    // The most significant mask bit represents the lowest frequency:
    // on equal sums the lexicographically earliest tuple wins.
    const L inf=1LL<<60;
    L best[26]={};
    unsigned mask[26]={};
    L bound=inf;
    for(int pass=bottleneck?0:1;pass<2;++pass){
        fill_n(best+1,n,inf);
        for(int i=0;i<loaded;i++){
            for(int j=min(i+1,n);j>0;--j){
                L d=weights[25*src[i]+dst[j-1]];
                if(!pass){best[j]=min(best[j],max(best[j-1],d));continue;}
                if(d>bound||best[j-1]==inf)continue;
                unsigned chosen=mask[j-1]|(1u<<(24-src[i]));
                L total=best[j-1]+d;
                if(total<best[j]||(total==best[j]&&chosen>mask[j])){
                    best[j]=total;mask[j]=chosen;
                }
            }
        }
        if(!pass)bound=best[n];
    }
    return mask[n];
}
#endif
static thread_local Task* task;
struct Failure{int code;};
static U checked(I reg,U result){
    if(result){task->reg=reg;task->rc=result;throw Failure{1};}
    return result;
}
// Use the verified, already-open Studio handle. No second open/close or driver search.
#define spcm_hOpen(name) (task->h)
#define spcm_vClose(h) ((void)0)
#define spcm_dwGetErrorInfo_i32 task->err
#define spcm_dwGetParam_i32 task->get
#define spcm_dwGetParam_i64 task->get64
#define spcm_dwSetParam_i32(h,r,v) checked((r),task->set((h),(r),(v)))
#define spcm_dwSetParam_i64(h,r,v) checked((r),task->wide((h),(r),(v)))
#define spcm_dwDefTransfer_i64(h,b,d,n,p,o,l) checked(SPC_SEQMODE_WRITESEGMENT,task->dma(h,b,d,n,p,o,l))
#include "common/spcm_lib_card.cpp"
#undef spcm_dwGetParam_i32
#define spcm_dwGetParam_i32(h,r,v) checked((r),task->get((h),(r),(v)))
static void require(bool ok){if(!ok)throw Failure{2};}
static void verify(I r,I expected){
    I value=0;spcm_dwGetParam_i32(task->h,r,&value);
    if(value!=expected){task->reg=r;throw Failure{3};}
}
static void event(int code,const Timing* timing=nullptr){
    auto& s=*task->stream;
    if(s.halt.load(memory_order_relaxed))throw Failure{0};
    if(!code)return;
    const auto pos=s.head.load(memory_order_relaxed);
    if(pos-s.tail.load(memory_order_acquire)>=Stream::capacity){
        s.lost.fetch_add(1,memory_order_relaxed);
        return;
    }
    auto& r=s.entries[pos%Stream::capacity];
    r.code=code;
#ifdef SELECT_OPT
    if(code>=10&&code<=13)memcpy(r.bits,task->bits,sizeof(r.bits));
#endif
    if(code==5){
        memcpy(r.dest,task->dest,sizeof(r.dest));
        memcpy(r.bits,task->bits,sizeof(r.bits));
        r.timing=*timing;
    }
    s.head.store(pos+1,memory_order_release);
}
struct Core{
    Task& t;
    ST_SPCM_CARDINFO stCard{};
    const int trapNum=25;
    int trapArrayLength,rearrLength;
    const int16* trapArrayData;
    void* pvBuffer=nullptr;
    vector<int16> rearrData,xRearrData,yRearrData;
    const int16* xRearrDataList[25][25];
    Timing stamp{};
    string tempAtomState;
#ifdef SELECT_OPT
    string scratch;
#endif
    explicit Core(Task& a):t(a),trapArrayLength(a.period*2),rearrLength(a.frames),trapArrayData(a.data),
#ifdef SELECT_OPT
        xRearrData(a.m){
        scratch.reserve(25);tempAtomState.reserve(25);
#else
        rearrData(size_t(a.frames)*2),xRearrData(a.m),yRearrData(a.m){
#endif
        for(int i=0;i<25;i++)for(int j=0;j<25;j++)xRearrDataList[i][j]=t.moves+size_t(25*i+j)*t.m;
    }
    uint64 allocated=0;
    void* alloc(uint64 n){allocated=n;auto p=pvAllocMemPageAligned(n);require(p!=nullptr);return p;}
    ~Core(){
        if(pvBuffer && !t.set(t.h,SPC_M2CMD,M2CMD_CARD_STOP|M2CMD_DATA_STOPDMA))
            vFreeMemPageAligned(pvBuffer,allocated);
    }
    void delayXms(int ms){Sleep(ms);}
    void vDoCardSetup(ST_SPCM_CARDINFO* pstCard,bool exTrig)
{
    

    require(bSpcMInitCardByIdx(pstCard, t.index));

    require(bSpcMSetupClockPLL(pstCard, t.rate, false));

    require(bSpcMSetupModeRepSequence(pstCard, CHANNEL0 | CHANNEL1, t.maxseg));
    if (exTrig==false)
        require(bSpcMSetupTrigSoftware(pstCard,false));
    else
        require(bSpcMSetupTrigExternal(pstCard, SPC_TM_POS, false));

    require(bSpcMSetupAnalogOutputChannel(pstCard, 0, t.span[0], 0, 0));
    require(bSpcMSetupAnalogOutputChannel(pstCard, 1, t.span[1], 0, 0));
}
void vDoTrapArraySetup()
{
    int64 llSegment, llLoop, llNext, llCondition, llValue;
    int32 lStep;
    spcm_dwSetParam_i32(stCard.hDrv, SPCM_X0_MODE, SPCM_XMODE_ASYNCIN);
    spcm_dwSetParam_i32(stCard.hDrv, SPCM_X1_MODE, SPCM_XMODE_ASYNCOUT);
    spcm_dwSetParam_i32(stCard.hDrv, SPCM_XX_ASYNCIO, 0);
    spcm_dwSetParam_i32(stCard.hDrv, SPC_SEQMODE_STARTSTEP, 0);


    pvBuffer = alloc(trapArrayLength*2);
    spcm_dwSetParam_i32(stCard.hDrv, SPC_SEQMODE_WRITESEGMENT, 0);
    spcm_dwSetParam_i32(stCard.hDrv, SPC_SEQMODE_SEGMENTSIZE, trapArrayLength/2);
    memcpy(((uint8*)pvBuffer), ((uint8*)trapArrayData), trapArrayLength*2);
    delayXms(2);
    spcm_dwDefTransfer_i64(stCard.hDrv, SPCM_BUF_DATA, SPCM_DIR_PCTOCARD, 0, pvBuffer, 0, trapArrayLength * 2);
    spcm_dwSetParam_i32(stCard.hDrv, SPC_M2CMD, M2CMD_DATA_STARTDMA | M2CMD_DATA_WAITDMA);
    delayXms(2);
    vFreeMemPageAligned(pvBuffer, trapArrayLength * 2);pvBuffer=nullptr;


    lStep = 0;
    llSegment = 0;
    llLoop = 1;
    llNext = 1;
    llCondition = SPCSEQ_ENDLOOPONTRIG;
    llValue = (llCondition << 32) | (llLoop << 32) | (llNext << 16) | (llSegment);
    spcm_dwSetParam_i64(stCard.hDrv, SPC_SEQMODE_STEPMEM0 + lStep, llValue);


    lStep = 1;
    llSegment = 0;
    llLoop = 1;
    llNext = 0;
    llCondition = SPCSEQ_ENDLOOPALWAYS;
    llValue = (llCondition << 32) | (llLoop << 32) | (llNext << 16) | (llSegment);
    spcm_dwSetParam_i64(stCard.hDrv, SPC_SEQMODE_STEPMEM0 + lStep, llValue);

}
    bool snapshot(string& out){
        t.bits[0]=0;
        HANDLE h=OpenFileMappingW(FILE_MAP_READ,FALSE,t.name);
        if(!h)return false;
        SYSTEM_INFO si;GetSystemInfo(&si);
        DWORD delta=t.offset%si.dwAllocationGranularity;
        auto base=(const char*)MapViewOfFile(h,FILE_MAP_READ,0,t.offset-delta,delta+25);
        CloseHandle(h);
        if(!base)return false;
        memcpy(t.bits,base+delta,25);t.bits[25]=0;
        MemoryBarrier();
        bool stable=memcmp(t.bits,base+delta,25)==0;
        UnmapViewOfFile(base);
        if(!stable)return false;
        out.assign(t.bits,25);
        return out.find_first_not_of("01")==string::npos;
    }
    int step2withAVX2andMemory(){
#ifdef SELECT_OPT
        auto& atomState=scratch;
        auto output=static_cast<int16*>(pvBuffer); // Previous transfer completed with WAITDMA.
#else
        string atomState;
        auto output=rearrData.data();
#endif
        if(!snapshot(atomState))return 10;
        int isAtom[25]={},k1=0;
            for (int i = 0; i < trapNum; i++)
    {
        if (atomState[i] == '1')
        {
            isAtom[k1] = i;
            k1++;
        }
    }
        if(atomState==tempAtomState)return 11;
        tempAtomState=atomState;
        int atomNum=t.count?t.count:k1;
        if(k1<atomNum||!atomNum)return 12;
        int useAtom[25];
        int left=t.start?t.start-1:(25-atomNum)/2;
        fill_n(t.dest,25,-1);
        for(int j=0;j<atomNum;j++){
            useAtom[j]=t.target[0]<0?left+j:t.target[j];
            require(useAtom[j]>=0&&useAtom[j]<25);
#ifndef SELECT_OPT
            t.dest[isAtom[j]]=useAtom[j];
#endif
        }
#ifdef SELECT_OPT
        if(k1>atomNum){
            unsigned chosen=chooseSites(isAtom,k1,useAtom,atomNum);
            int selected=0;
            for(int i=0;i<25;i++)if(chosen&(1u<<(24-i)))isAtom[selected++]=i;
            require(selected==atomNum);
        }
        for(int j=0;j<atomNum;j++)t.dest[isAtom[j]]=useAtom[j];
#endif
        // Current task bank includes phase-continuous gates and a static return.
        QueryPerformanceCounter(&stamp.planned);
        double stats[7]={};
        int rc=t.assemble(output,nullptr,t.data,t.basis,t.moves,t.rotation,t.dest,stats,
            t.period,2,0,25,t.g,t.m,t.r,t.unit,t.drive,4+t.automatic);
        if(rc==-2)return 13;
        require(rc==0);
        int total=t.g+t.m+t.r;
        if(t.frames>total)memcpy(output+2*total,t.data+2*(t.period-(t.frames-total)),4ULL*(t.frames-total));
        // Original 16-bit AVX2 and XY interleave apply to unit-gain sweeps only.
        // Compare against checked 32-bit synthesis before DMA, never allow wrap.
        if(t.drive==1.0&&t.unit==1.0&&stats[1]==1.0&&t.m%16==0){
            int rearrLength=t.m;
                __m256i load1 = _mm256_setzero_si256();
    __m256i sum256 = _mm256_setzero_si256();
        if (atomNum == 1)
            for (uint64_t i = 0; i < rearrLength; i += 16)
            {
                sum256 = _mm256_loadu_si256((__m256i*) & xRearrDataList[isAtom[0]][useAtom[0]][i]);
                _mm256_storeu_si256((__m256i*) & xRearrData[i], sum256);
            }
        else
            for (uint64_t i = 0; i < rearrLength; i += 16)
            {
                sum256 = _mm256_loadu_si256((__m256i*) & xRearrDataList[isAtom[0]][useAtom[0]][i]);
                for (unsigned int j = 1; j < atomNum; ++j)
                {
                    load1 = _mm256_loadu_si256((__m256i*) & xRearrDataList[isAtom[j]][useAtom[j]][i]);
                    sum256 = _mm256_add_epi16(load1, sum256);
                }
                _mm256_storeu_si256((__m256i*) & xRearrData[i], sum256);
            }
#ifdef SELECT_OPT
            // The checked assembler already interleaved Y. Check X in 8-lane blocks.
            for(int i=0;i<rearrLength;i+=8){
                auto xy=_mm256_loadu_si256((const __m256i*)(output+2*(t.g+i)));
                auto x=_mm256_cvtepi16_epi32(_mm_loadu_si128((const __m128i*)(xRearrData.data()+i)));
                auto diff=_mm256_xor_si256(xy,x);
                if(!_mm256_testz_si256(diff,_mm256_set1_epi32(65535)))throw Failure{7};
            }
#else
            for(int i=0;i<rearrLength;i++){
                if(xRearrData[i]!=rearrData[2*(t.g+i)])throw Failure{7};
                yRearrData[i]=t.data[2*((t.g+i)%t.period)+1];
            }
            int16* rearrData=this->rearrData.data()+2*t.g;
                int j;
    uint64_t k = 0;
    for (uint64_t i = 0; i < rearrLength; ++i)
    {
        for (j = 0; j < 2; ++j)
        {
            if (j == 0)
                rearrData[k] = xRearrData[i];
            else
                rearrData[k] = yRearrData[i];
            ++k;
        }
    }
#endif
        }
        return 0;
    }
    void setupAtomPhase(){
        require(t.repeat && t.legs>0 && t.legs<=4094 && t.route && t.segments>0 && t.buffers);
        require(t.dynamic==t.segments+1 && t.dynamic<t.maxseg);
        for(int k=0;k<t.segments;k++){
            event(0);
            const auto& b=t.buffers[k];
            require(b.data && b.frames>=192 && b.frames%32==0);
            spcm_dwSetParam_i32(t.h,SPC_SEQMODE_WRITESEGMENT,k+1);
            spcm_dwSetParam_i32(t.h,SPC_SEQMODE_SEGMENTSIZE,b.frames);
            spcm_dwDefTransfer_i64(t.h,SPCM_BUF_DATA,SPCM_DIR_PCTOCARD,0,b.data,0,4ULL*b.frames);
            spcm_dwSetParam_i32(t.h,SPC_M2CMD,M2CMD_DATA_STARTDMA|M2CMD_DATA_WAITDMA);
        }
        // 0 waits on initial, 1 is published only after dynamic DMA.
        // 2 waits on initial again, 3 moves, 4 waits on B, etc.
        auto step=[&](int i,int segment,int next,bool wait){
            require(i<8192 && next<8192 && segment>=0 && segment<=t.segments);
            int64 word=(1LL<<32)|(int64(next)<<16)|segment;
            if(wait)word|=int64(SPCSEQ_ENDLOOPONTRIG)<<32;
            spcm_dwSetParam_i64(t.h,SPC_SEQMODE_STEPMEM0+i,word);
        };
        step(2,0,3,true);
        for(int j=0;j<t.legs;j++){
            auto leg=t.route[j];
            bool last=j+1==t.legs;
            int k=3+2*j;
            require(leg.move>0 && (last&&!t.jump ? leg.hold==0 : leg.hold>0));
            step(k,leg.move,last&&!t.jump?0:k+1,false);
            if(!last||t.jump)step(k+1,leg.hold,last?0:k+2,true);
        }
        event(14);
    }
    void waitAtomPhase(){
        int last=0;
        auto tick=GetTickCount64();
        ULONGLONG deadline=0;
        for(;;){
            auto now=GetTickCount64();
            if(now!=tick){
                event(0);tick=now;
                if((read(SPC_M2STATUS)&0xc06)!=2)throw Failure{4};
            }
            int pos=read(SPC_SEQMODE_STATUS)&65535;
            if(pos>1+2*t.legs+t.jump)throw Failure{4};
            if(!pos && last){
                // A spurious extra edge cannot replay the last shot.
                spcm_dwSetParam_i64(t.h,SPC_SEQMODE_STEPMEM0+1,1LL<<32);
                event(8);
                return;
            }
            if(pos<last)throw Failure{4};
            if(pos!=last){
                last=pos;
                if(pos%2){
                    int n=pos==1?t.frames:t.buffers[t.route[(pos-3)/2].move-1].frames;
                    deadline=now+1000+1000ULL*n/t.rate;
                }else deadline=0;
                event(100+pos);
            }
            if(deadline && now>deadline)throw Failure{4};
            Sleep(0);
        }
    }
    void runTrapArray(){
        int64 llSegment,llLoop,llNext,llCondition,llValue;
        int32 lStep,SPCM_X0=0;
        event(0);
        spcm_dwSetParam_i32(t.h,SPC_M2CMD,M2CMD_CARD_RESET);
        vDoCardSetup(&stCard,true);
        verify(SPC_CHENABLE,3);verify(SPC_CHCOUNT,2);verify(SPC_MIINST_BYTESPERSAMPLE,2);
        verify(SPC_CARDMODE,SPC_REP_STD_SEQUENCE);verify(SPC_SEQMODE_MAXSEGMENTS,t.maxseg);
        verify(SPC_AMP0,t.span[0]);verify(SPC_AMP1,t.span[1]);
        verify(SPC_ENABLEOUT0,1);verify(SPC_ENABLEOUT1,1);
        verify(SPC_ENABLEOUT2,0);verify(SPC_ENABLEOUT3,0);
        verify(SPC_SAMPLERATE,t.rate);
        verify(SPC_TRIG_ORMASK,SPC_TMASK_EXT0);verify(SPC_TRIG_EXT0_MODE,SPC_TM_POS);
        verify(SPC_TRIG_TERM,0);verify(SPC_TRIG_EXT0_ACDC,COUPLING_DC);
        verify(SPC_TRIG_EXT0_LEVEL0,1500);verify(SPC_TRIG_EXT0_LEVEL1,800);
        event(1);
        vDoTrapArraySetup();
        if(t.legs)setupAtomPhase();
        verify(SPCM_X0_MODE,SPCM_XMODE_ASYNCIN);verify(SPCM_X1_MODE,SPCM_XMODE_ASYNCOUT);
        if(!t.repeat)spcm_dwSetParam_i64(t.h,SPC_SEQMODE_STEPMEM0+2,(1LL<<32)|(2LL<<16));
        event(2);
            spcm_dwSetParam_i32(stCard.hDrv, SPC_TIMEOUT, 5000);
    spcm_dwSetParam_i32(stCard.hDrv, SPC_M2CMD, M2CMD_CARD_START | M2CMD_CARD_ENABLETRIGGER);
    pvBuffer = alloc(rearrLength * 4);

    spcm_dwSetParam_i32(stCard.hDrv, SPC_M2CMD, M2CMD_CARD_FORCETRIGGER);
        auto deadline=GetTickCount64()+1000;
        while(!(read(SPC_M2STATUS)&M2STAT_CARD_TRIGGER)){
            event(0);if(GetTickCount64()>deadline)throw Failure{4};Sleep(1);
        }
        event(3);
        QueryPerformanceFrequency(&stamp.hz);
        bool saw=false,valid=false,finished=false;
        ULONGLONG tick=0;
        auto monitor=[&](){
            auto now=GetTickCount64();
            if(now!=tick){
                tick=now;event(0);
#ifdef SELECT_OPT
                if(finished && (read(SPC_SEQMODE_STATUS)&65535)!=2)throw Failure{4};
#endif
                if((read(SPC_M2STATUS)&0xc06)!=2)throw Failure{4};
            }
            if(valid
#ifdef SELECT_OPT
               && !finished // Single-shot STEP 2 is latched. Maintain periodic health checks below.
#endif
            ){
                int pos=read(SPC_SEQMODE_STATUS)&65535;
                if(pos>(t.repeat?1:2)||(finished&&pos!=2))throw Failure{4};
                if(pos==2&&!finished){finished=true;event(8);}
                if(pos==1&&!saw){saw=true;event(6);}
                if(pos==0&&saw){saw=false;event(7);}
            }
        };
        while(1){
            monitor();
            spcm_dwGetParam_i32(stCard.hDrv, SPCM_XX_ASYNCIO, &SPCM_X0);
            if(SPCM_X0%2==1){
                QueryPerformanceCounter(&stamp.begin);
                int reject=step2withAVX2andMemory();
                QueryPerformanceCounter(&stamp.generated);
                event(0);
                if((read(SPC_SEQMODE_STATUS)&65535)!=0)throw Failure{5};
                if(reject){
                    spcm_dwSetParam_i64(stCard.hDrv,SPC_SEQMODE_STEPMEM0+1,1LL<<32);
                    valid=false;event(reject);
                }else{
                                spcm_dwSetParam_i32(stCard.hDrv, SPC_SEQMODE_WRITESEGMENT, t.dynamic);
            spcm_dwSetParam_i32(stCard.hDrv, SPC_SEQMODE_SEGMENTSIZE, rearrLength);
#ifndef SELECT_OPT
            memcpy(((uint8*)pvBuffer), ((uint8*)rearrData.data()), rearrLength * 4);
#endif
            QueryPerformanceCounter(&stamp.dmaStart);
            spcm_dwDefTransfer_i64(stCard.hDrv, SPCM_BUF_DATA, SPCM_DIR_PCTOCARD, 0, pvBuffer, 0, rearrLength * 4);
            spcm_dwSetParam_i32(stCard.hDrv, SPC_M2CMD, M2CMD_DATA_STARTDMA | M2CMD_DATA_WAITDMA);
            QueryPerformanceCounter(&stamp.dmaDone);


            lStep = 1;
            llSegment = t.dynamic;
            llLoop = 1;
            llNext = t.legs||!t.repeat?2:0;
            llCondition = SPCSEQ_ENDLOOPALWAYS;
            llValue = (llCondition << 32) | (llLoop << 32) | (llNext << 16) | (llSegment);
            spcm_dwSetParam_i64(stCard.hDrv, SPC_SEQMODE_STEPMEM0 + lStep, llValue);
                    QueryPerformanceCounter(&stamp.end);
                    valid=true;event(5,&stamp);
                }
                if(valid&&t.legs){waitAtomPhase();valid=false;}
                if(valid&&!t.repeat){
                    while(1){monitor();Sleep(finished?5:0);}
                }
                while(SPCM_X0%2==1){
                    monitor();
                    spcm_dwGetParam_i32(stCard.hDrv,SPCM_XX_ASYNCIO,&SPCM_X0);
                }
                event(9);
            }
        }
    }
    int read(I r){I v;spcm_dwGetParam_i32(t.h,r,&v);return v;}
};
#ifdef SELECT_OPT
extern "C" __declspec(dllexport) int selectedV2(Task* p,int size,const L* grid,int minimizeMax){
    if(!grid||!p||size!=sizeof(Task)||p->count<0||p->count>25)return 6;
    for(int j=0;j<625;j++)if(grid[j]<0||grid[j]>(1LL<<50))return 6;
    weights=grid;bottleneck=minimizeMax!=0;
#else
extern "C" __declspec(dllexport) int originalV2(Task* p,int size){
#endif
    if(!p||size!=sizeof(Task)||!p->h||!p->assemble||!p->stream||!IsProcessorFeaturePresent(40))return 6;
    task=p;
    try{Core core(*p);core.runTrapArray();}
    catch(Failure f){return f.code;}catch(...){return 8;}
    return 0;
}

// Shared Spectrum setup for standard replay, segmented replay, routes and probes.
// Only enabled channels pass through bSpcMSetupAnalogOutputChannel (it enables output).
struct Setup {
    void *h;
    decltype(Task::set) set; decltype(Task::wide) wide;
    decltype(Task::get) get; decltype(Task::get64) get64; decltype(Task::err) err;
    I index,rate,channels,mask,span[4],segments,external,reg;
    U rc;
    L frames,loops;
};
extern "C" __declspec(dllexport) int sdkConfigure(Setup* s,int size){
    if(!s||size!=sizeof(Setup)||!s->h||!s->set||!s->wide||!s->get||!s->get64||!s->err||
        !s->channels||(s->channels&~15)||(s->mask&~s->channels))return 6;
    Task t{};
    t.h=s->h;t.set=s->set;t.wide=s->wide;t.get=s->get;t.get64=s->get64;t.err=s->err;
    task=&t;
    int result=0;
    try{
        ST_SPCM_CARDINFO card{};
        require(bSpcMInitCardByIdx(&card,s->index));
        require(card.lCardType==0x76622 && card.lMaxChannels==4 && card.eCardFunction==AnalogOut);
        for(int i=0;i<4;i++)if(!(s->mask&(1<<i)))
            spcm_dwSetParam_i32(t.h,SPC_ENABLEOUT0+i*100,0);
        require(bSpcMSetupClockPLL(&card,s->rate,false));
        require(card.llSetSamplerate==s->rate);
        if(s->segments){
            require(bSpcMSetupModeRepSequence(&card,s->channels,s->segments));
            spcm_dwSetParam_i32(t.h,SPC_SEQMODE_STARTSTEP,0);
        }else require(bSpcMSetupModeRepStdLoops(&card,s->channels,s->frames,s->loops));
        if(s->external){
            require(bSpcMSetupTrigExternal(&card,SPC_TM_POS,false));
            spcm_dwSetParam_i32(t.h,SPCM_X0_MODE,SPCM_XMODE_ASYNCIN);
        }else require(bSpcMSetupTrigSoftware(&card,false));
        for(int i=0;i<4;i++){
            if(s->mask&(1<<i))require(bSpcMSetupAnalogOutputChannel(&card,i,s->span[i],0,0));
            else spcm_dwSetParam_i32(t.h,SPC_AMP0+i*100,s->span[i]);
            spcm_dwSetParam_i32(t.h,SPC_CH0_STOPLEVEL+i,SPCM_STOPLVL_ZERO);
        }
        spcm_dwSetParam_i32(t.h,SPC_TIMEOUT,5000);
    }catch(Failure f){result=f.code;}catch(...){result=8;}
    s->reg=t.reg;s->rc=t.rc;task=nullptr;return result;
}
