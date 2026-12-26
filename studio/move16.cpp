// Parallel 1D chirps. Time in samples, phase in cycles inside the kernel.
#include <cmath>
#include <algorithm>
#include <vector>
#include <execution>
#include <memory>
#include <numeric>
#include <cstring>
#include <cstdint>
static constexpr double tau=6.2831853071795864769;
static double smooth(double x){return x*x*x*(10+x*(-15+6*x));}
#include <immintrin.h>
#define NOMINMAX
#include <windows.h>
#define API extern "C" __declspec(dllexport) int
// Only these two build functions evaluate oscillators.
API basis(float* dst,int period,const double* tone){
    for(int t=0;t<period;t++){
        double phase=tau*(tone[2]+tone[0]*t);
        dst[t]=float(tone[1]*std::sin(phase));
        dst[t+period]=float(tone[1]*std::cos(phase));
    }
    return 0;
}
// TrapControlApp run_rearrange_core: cum_s[n] excludes s[n].
API profile(double* cumulative,int n,int kind,double r){
    if(n<2||kind<0||kind>4||!(r>0&&r<=.5))return -1;
    cumulative[0]=0;
    for(int i=0;i<n;++i){
        double u=double(i)/(n-1),v=1-u,s;
        if(kind==0)s=smooth(u);
        else if(kind==1)s=u*u*(3-2*u);
        else if(kind==2)s=u;
        else if(kind==4)s=(1-std::cos(.5*tau*u))/2;
        else s=u<r?u*u/(2*r*(1-r)):u>1-r?1-v*v/(2*r*(1-r)):(u-r/2)/(1-r);
        cumulative[i+1]=cumulative[i]+s;
    }
    return 0;
}
static int makeTrajectory(bool align,int16_t* dst,int gate,int sweep,const double* cumulative,
               const double* src,const double* target,double unit,double* rotation){
    // Frequencies in cycles/sample. Start immediately after the empty-site gate.
    double start=src[2]+src[0]*gate,df=target[0]-src[0];
    double delta=src[2]-target[2]+df*(cumulative[sweep]-sweep-gate);
    double mismatch=align?std::remainder(delta,1.):0.;
    for(int j=0;j<sweep;j++){
        double phase=start+src[0]*j+df*cumulative[j]-mismatch*smooth(double(j)/sweep);
        double amp=src[1]+(target[1]-src[1])*(double(j)/(sweep-1));
        double x=(amp/unit)*std::sin(tau*phase);
        if(!std::isfinite(x)||std::abs(x)>=32767.5)return -1;
        dst[j]=int16_t(std::lround(x));
    }
    if(align)delta=0.;
    rotation[0]=std::cos(tau*delta);
    rotation[1]=std::sin(tau*delta);
    return 0;
}
API trajectory(int16_t* dst,int gate,int sweep,const double* cumulative,
               const double* src,const double* target,double unit,double* rotation){return makeTrajectory(false,dst,gate,sweep,cumulative,src,target,unit,rotation);}
API alignedTrajectory(int16_t* dst,int gate,int sweep,const double* cumulative,
               const double* src,const double* target,double unit,double* rotation){return makeTrajectory(true,dst,gate,sweep,cumulative,src,target,unit,rotation);}
__declspec(noinline) static void add8(int32_t* sum,const int16_t* src,int len){
    for(int i=0;i<len;i+=8){
        auto x=_mm256_cvtepi16_epi32(_mm_loadu_si128((const __m128i*)(src+i)));
        auto s=_mm256_loadu_si256((const __m256i*)(sum+i));
        _mm256_storeu_si256((__m256i*)(sum+i),_mm256_add_epi32(s,x));
    }
}
// Reuse 16 KiB of sums per block. Keep the table order unchanged.
__declspec(noinline) static void combine(double* sum,const float* in,int period,int len,const double* rot){
    auto co=_mm256_set1_pd(rot[0]),si=_mm256_set1_pd(rot[1]);
    for(int i=0;i<len;i+=4){
        auto a=_mm256_cvtps_pd(_mm_loadu_ps(in+i));
        auto b=_mm256_cvtps_pd(_mm_loadu_ps(in+i+period));
        auto v=_mm256_add_pd(_mm256_mul_pd(co,a),_mm256_mul_pd(si,b));
        _mm256_storeu_pd(sum+i,_mm256_add_pd(_mm256_loadu_pd(sum+i),v));
    }
}
static inline void storeCodes(int16_t* dst,const int16_t* otherLane,__m256d x,__m128i mask,int ch){
        const auto sign=_mm256_set1_pd(-0.0);
        // Round ties away from zero without adding 0.5 to a value just below a tie.
        auto q=_mm256_cvttpd_epi32(x);
        auto fraction=_mm256_andnot_pd(sign,_mm256_sub_pd(x,_mm256_cvtepi32_pd(q)));
        auto adjust=_mm256_and_pd(_mm256_cmp_pd(fraction,_mm256_set1_pd(.5),_CMP_GE_OQ),
            _mm256_or_pd(_mm256_and_pd(sign,x),_mm256_set1_pd(1.)));
        auto codes=_mm_add_epi32(q,_mm256_cvttpd_epi32(adjust));
        if(ch)codes=_mm_slli_epi32(codes,16);
        auto other=_mm_loadu_si128((const __m128i*)(otherLane));
        _mm_storeu_si128((__m128i*)(dst),_mm_or_si128(_mm_and_si128(mask,codes),_mm_andnot_si128(mask,other)));
}
// Each accumulator stays in a register until every input has contributed.
// A block of 32 samples occupies exactly one cache line per source.
__declspec(noinline) static void sumPairs(int32_t* dst,const int16_t* const* rows,int count,int length){
    for(int t=0;t<length;t+=32){
        auto a=_mm256_setzero_si256(),b=a,c=a,d=a;
        for(int j=0;j<count;j++){
            auto p=(const __m128i*)(rows[j]+t);
            a=_mm256_add_epi32(a,_mm256_cvtepi16_epi32(_mm_loadu_si128(p)));
            b=_mm256_add_epi32(b,_mm256_cvtepi16_epi32(_mm_loadu_si128(p+1)));
            c=_mm256_add_epi32(c,_mm256_cvtepi16_epi32(_mm_loadu_si128(p+2)));
            d=_mm256_add_epi32(d,_mm256_cvtepi16_epi32(_mm_loadu_si128(p+3)));
        }
        auto q=(__m256i*)(dst+t);
        _mm256_storeu_si256(q,a);_mm256_storeu_si256(q+1,b);
        _mm256_storeu_si256(q+2,c);_mm256_storeu_si256(q+3,d);
    }
}
// Fast path only for unclipped two-channel transitions. If a sample needs
// gain limiting, the original scalar pass recomputes both windows together.
__declspec(noinline) static bool transition(int16_t* out,const int16_t* initial,
    const double* fixed,const double* mix,int begin,int end,int period,int ch,
    double drive,double& peak,int& where){
    const auto sign=_mm256_set1_pd(-0.0),limit=_mm256_set1_pd(32767.5);
    const auto mask=_mm_set1_epi32(ch?int(0xffff0000u):65535);
    int pos=begin%period;
    for(int t=begin;t<end;t+=4){
        auto base=_mm256_loadu_pd(fixed+t-begin);
        auto x=_mm256_add_pd(base,_mm256_mul_pd(_mm256_set1_pd(drive),_mm256_loadu_pd(mix+(t-begin))));
        auto mag=_mm256_andnot_pd(sign,x);
        auto ok=_mm256_and_pd(_mm256_cmp_pd(mag,limit,_CMP_LT_OQ),
                              _mm256_cmp_pd(_mm256_andnot_pd(sign,base),limit,_CMP_LT_OQ));
        if(_mm256_movemask_pd(ok)!=15)return false;
        if(_mm256_movemask_pd(_mm256_cmp_pd(mag,_mm256_set1_pd(peak),_CMP_GT_OQ))){
            double v[4];_mm256_storeu_pd(v,mag);
            for(int k=0;k<4;k++)if(v[k]>peak){peak=v[k];where=t+k;}
        }
        storeCodes(out+2*t,initial+2*pos,x,mask,ch);
        pos+=4;if(pos==period)pos=0;
    }
    return true;
}
// The v2 two-lane path can validate, round and interleave the sweep in one pass.
// On any out-of-range sample the scalar path recomputes the gain for the entire move.
__declspec(noinline) static bool emitSweep(int16_t* out,const int16_t* initial,
    const int32_t* sum,int period,int gate,int sweep,int ch,double unit,double drive,
    double& peak,int& where){
    const auto sign=_mm256_set1_pd(-0.0),limit=_mm256_set1_pd(32767.5);
    const auto scale=_mm256_set1_pd(unit),gain=_mm256_set1_pd(drive);
    const auto mask=_mm_set1_epi32(ch?int(0xffff0000u):65535);
    int pos=gate%period;
    for(int j=0;j<sweep;j+=4){
        auto v=_mm256_cvtepi32_pd(_mm_loadu_si128((const __m128i*)(sum+j)));
        auto x=_mm256_mul_pd(_mm256_mul_pd(v,scale),gain);
        auto mag=_mm256_andnot_pd(sign,x);
        if(_mm256_movemask_pd(_mm256_cmp_pd(mag,limit,_CMP_LT_OQ))!=15)return false;
        if(_mm256_movemask_pd(_mm256_cmp_pd(mag,_mm256_set1_pd(peak),_CMP_GT_OQ))){
            double a[4];_mm256_storeu_pd(a,mag);
            for(int k=0;k<4;k++)if(a[k]>peak){peak=a[k];where=gate+j+k;}
        }
        storeCodes(out+2*(gate+j),initial+2*pos,x,mask,ch);
        pos+=4;if(pos==period)pos=0;
    }
    return true;
}
// Split only at the static period boundary. Preserve the tone accumulation order.
__declspec(noinline) static void addWindow(double* dst,const float* src,int offset,int length,int period,bool simd){
    int pos=offset%period;
    while(length){
        int n=std::min(length,period-pos),k=0;
        if(simd){
            for(;k+4<=n;k+=4){
                auto a=_mm256_cvtps_pd(_mm_loadu_ps(src+pos+k));
                _mm256_storeu_pd(dst+k,_mm256_add_pd(_mm256_loadu_pd(dst+k),a));
            }
        }
        for(;k<n;k++)dst[k]+=src[pos+k];
        dst+=n;length-=n;pos=0;
    }
}
// With unit scale and full drive, the sums are already DAC codes.
// Retain 32-bit precision until the range check. Strict greater-than
// preserves the earliest maximum, including ties across adjacent tiles.
__declspec(noinline) static bool emitCodes(int16_t* out,const int16_t* initial,
    const int32_t* sums,int period,int begin,int len,int ch,double& peak,int& where){
    const auto mask=_mm256_set1_epi32(ch?int(0xffff0000u):65535);
    auto maximum=_mm256_setzero_si256();
    int pos=begin%period;
    for(int t=0;t<len;t+=8){
        auto x=_mm256_loadu_si256((const __m256i*)(sums+t));
        maximum=_mm256_max_epi32(maximum,_mm256_abs_epi32(x));
        auto other=_mm256_loadu_si256((const __m256i*)(initial+pos*2));
        if(ch)x=_mm256_slli_epi32(x,16);
        _mm256_storeu_si256((__m256i*)(out+(begin+t)*2),
            _mm256_or_si256(_mm256_and_si256(mask,x),_mm256_andnot_si256(mask,other)));
        pos+=8;if(pos==period)pos=0;
    }
    int lanes[8];_mm256_storeu_si256((__m256i*)lanes,maximum);
    const int value=*std::max_element(lanes,lanes+8);
    if(value>32767)return false;
    peak=value;
    for(int t=0;t<len;t+=8){
        auto x=_mm256_abs_epi32(_mm256_loadu_si256((const __m256i*)(sums+t)));
        unsigned bits=_mm256_movemask_ps(_mm256_castsi256_ps(_mm256_cmpeq_epi32(x,_mm256_set1_epi32(value))));
        if(bits){unsigned long k;_BitScanForward(&k,bits);where=begin+t+k;break;}
    }
    return true;
}

// Two loaded sites: fuse lookup, addition, peak scan and interleaving.
// Saturating arithmetic is only a detector. A rail hit (including -32768)
// rejects the whole fast path, so the full-precision solver makes the decision.
__declspec(noinline) static bool emitTwo(int16_t* out,const int16_t* initial,
    const int16_t* a,const int16_t* b,int period,int begin,int len,int ch,double& peak,int& where){
    auto maximum=_mm256_setzero_si256();
    int pos=begin%period;
    auto load=[](const int16_t* p){return _mm256_loadu_si256((const __m256i*)p);};
    for(int t=0;t<len;t+=16){
        auto x=_mm256_adds_epi16(load(a+t),load(b+t));
        maximum=_mm256_max_epu16(maximum,_mm256_abs_epi16(x));
        auto lo=_mm256_permute4x64_epi64(x,0x50);
        auto hi=_mm256_permute4x64_epi64(x,0xfa);
        auto p=initial+2*pos;
        auto q=(__m256i*)(out+2*(begin+t));
        if(ch){
            _mm256_storeu_si256(q,_mm256_blend_epi16(load(p),_mm256_unpacklo_epi16(lo,lo),0xaa));
            _mm256_storeu_si256(q+1,_mm256_blend_epi16(load(p+16),_mm256_unpacklo_epi16(hi,hi),0xaa));
        }else{
            _mm256_storeu_si256(q,_mm256_blend_epi16(load(p),_mm256_unpacklo_epi16(lo,lo),0x55));
            _mm256_storeu_si256(q+1,_mm256_blend_epi16(load(p+16),_mm256_unpacklo_epi16(hi,hi),0x55));
        }
        pos+=16;if(pos==period)pos=0;
    }
    uint16_t lanes[16];_mm256_storeu_si256((__m256i*)lanes,maximum);
    int value=*std::max_element(lanes,lanes+16);
    if(value>=32767)return false;
    peak=value;
    for(int t=0;t<len;t+=16){
        auto x=_mm256_abs_epi16(_mm256_add_epi16(load(a+t),load(b+t)));
        unsigned bits=_mm256_movemask_epi8(_mm256_cmpeq_epi16(x,_mm256_set1_epi16((short)value)));
        if(bits){unsigned long k;_BitScanForward(&k,bits);where=begin+t+k/2;break;}
    }
    return true;
}

// Partition by sample index, never by tone. Each task writes disjoint
// samples; a failed range is discarded and retried by the gain solver.
static bool parallelRestore(int16_t* out,const int16_t* initial,const float* tones,
        const int16_t* library,const int* destinations,double* stats,int period,
        int ch,int n,int gate,int sweep,int release,double unit,double drive){
    const int16_t* pairs[128];
    const float *sources[128],*targets[128],*drops[128];
    int count=0,kept=0,dropped=0;
    for(int i=0;i<n;++i){
        int j=destinations[i];
        if(j==-1)continue;
        if(j>=n||j< -2)return false;
        auto a=tones+size_t(i)*2*period;
        if(j<0){drops[dropped++]=a;j=i;}
        else targets[kept++]=tones+size_t(j)*2*period;
        sources[count]=a;
        pairs[count++]=library+(size_t(i)*n+j)*sweep;
    }
    constexpr int chunk=16384,window=4096;
    const int start=gate+sweep,last=start+release;
    const int ng=(gate+window-1)/window,ns=(sweep+chunk-1)/chunk,nr=(release+window-1)/window;
    const int tasks=2*ng+ns+nr;
    struct Range {double peak=0;int where=0;bool ok=false;};
    std::vector<Range> result(tasks);
    std::vector<int> ids(tasks);
    std::iota(ids.begin(),ids.end(),0);
    auto work=[&](int id){
        auto& r=result[id];
        if(id>=ng && id<ng+ns){
            int offset=(id-ng)*chunk,len=std::min(chunk,sweep-offset);
            if(count==2 && unit==1. && drive==1. && period%16==0 && gate%16==0){
                r.ok=emitTwo(out,initial,pairs[0]+offset,pairs[1]+offset,period,gate+offset,len,ch,r.peak,r.where);
                return;
            }
            const int16_t* rows[128];
            for(int k=0;k<count;++k)rows[k]=pairs[k]+offset;
            alignas(32) int32_t sums[chunk];
            sumPairs(sums,rows,count,len);
            if(unit==1. && drive==1. && period%8==0 && gate%8==0)
                r.ok=emitCodes(out,initial,sums,period,gate+offset,len,ch,r.peak,r.where);
            else r.ok=emitSweep(out,initial,sums,period,gate+offset,len,ch,unit,drive,r.peak,r.where);
            return;
        }
        bool first=id<ng, middle=!first && id<ng+ns+nr;
        int offset=(first?id:middle?id-ng-ns:id-ng-ns-nr)*window;
        int len=std::min(window,(middle?release:gate)-offset);
        int begin=(first?0:middle?start:last)+offset;
        alignas(32) double mix[window]={},fixed[window]={};
        if(first){
            for(int k=0;k<count;++k)addWindow(mix,sources[k],begin,len,period,true);
        }else{
            for(int k=0;k<kept;++k)addWindow(fixed,targets[k],begin,len,period,true);
            if(middle)for(int k=0;k<dropped;++k)addWindow(mix,drops[k],begin,len,period,true);
        }
        int pos=begin%period;
        for(int t=0;t<len;++t){
            double q=smooth(double(offset+t)/(middle?release:gate));
            if(first){
                fixed[t]=initial[pos*2+ch]*(1-q);
                mix[t]*=q;
            }else if(middle){
                double x=fixed[t];
                fixed[t]=x*q;
                mix[t]=(mix[t]+x)*(1-q);
            }else fixed[t]=fixed[t]*(1-q)+initial[pos*2+ch]*q;
            if(++pos==period)pos=0;
        }
        r.ok=transition(out,initial,fixed,mix,begin,begin+len,period,ch,drive,r.peak,r.where);
    };
    std::for_each(std::execution::par,ids.begin(),ids.end(),work);
    double peak=0;int where=0;
    for(auto& r:result){
        if(!r.ok)return false;
        if(r.peak>peak){peak=r.peak;where=r.where;}
    }
    stats[0]=stats[3]=peak;stats[1]=drive;stats[2]=where;
    stats[4]=1.;stats[5]=0.;stats[6]=1.;
    return true;
}

API assemble(int16_t* out,int16_t* final,const int16_t* initial,
             const float* tones,const int16_t* library,const double* rotations,const int* destinations,double* stats,
             int period,int stride,int ch,int n,int gate,int sweep,int release,
             double unit,double drive,int automatic) noexcept try {
    if(period<=0||stride<1||stride>4||ch<0||ch>=stride||n<1||n>128||gate<=0||
       release<=0||sweep<=0||sweep%8||!(drive>0&&drive<=1)||!(unit>0))return -1;
    const bool restore=(automatic&4)!=0;
    automatic&=3;
    const int restoreStart=gate+sweep+release;
    const int total=restoreStart+(restore?gate:0);
    if(restore && automatic!=2 && stride==2 && period%4==0 && gate%4==0 &&
       release%4==0 && sweep>=131072 && sweep%32==0 && IsProcessorFeaturePresent(40) &&
       parallelRestore(out,initial,tones,library,destinations,stats,period,ch,n,gate,sweep,release,unit,drive))return 0;
    static thread_local std::vector<int32_t> sum;
    sum.resize(sweep);
    static thread_local std::vector<double> mix,fixed;
    mix.resize(total);
    fixed.resize(total-sweep);
    std::fill_n(mix.data(),gate,0.);
    std::fill_n(mix.data()+gate+sweep,release,0.);
    auto kept=std::make_unique_for_overwrite<double[]>(restore?release+gate:period);
    bool simd=IsProcessorFeaturePresent(40)!=0; // PF_AVX2_INSTRUCTIONS_AVAILABLE
    stats[6]=simd;
    const int16_t* pairs[128];
    const float* outputs[128];
    const double* weights[128];
    int np=0,no=0;
    for(int i=0;i<n;i++){
        int dest=destinations[i];
        if(dest==-1)continue;
        if(dest>=n||dest< -2)return -1;
        int j=dest==-2?i:dest;
        auto pair=library+(size_t(i)*n+j)*sweep;
        pairs[np++]=pair;
        auto a=tones+size_t(i)*2*period;
        auto b=tones+size_t(j)*2*period;
        addWindow(mix.data(),a,0,gate,period,simd);
        if(dest<0){
            addWindow(mix.data()+gate+sweep,a,gate+sweep,release,period,simd);
        }else{
            auto rot=rotations+2*(i*n+j);
            weights[no]=rot;outputs[no++]=b;
        }
    }
    if(simd && sweep%32==0)sumPairs(sum.data(),pairs,np,sweep);
    else {
    std::fill(sum.begin(),sum.end(),0);
    for(int base=0;base<sweep;base+=4096){
        int len=std::min(4096,sweep-base);
        for(int i=0;i<np;i++){
            if(simd)add8(sum.data()+base,pairs[i]+base,len);
            else for(int t=base;t<base+len;t++)sum[t]+=pairs[i][t];
        }
    }
    }
    const bool analyze=automatic==2;
    double endScale=1.;
    if(restore){
        // Only the two transition windows need a sum of retained trap tones.
        std::fill_n(kept.get(),release+gate,0.);
        for(int i=0;i<no;i++)
            addWindow(kept.get(),outputs[i],gate+sweep,release+gate,period,simd);
        stats[4]=1.;stats[5]=0.;
    }else{
        // Split time, never tones. Every sample retains the original accumulation order.
        // Each range owns both its peak and the corresponding rotated destination samples.
        constexpr int tile=2048;
        const int tiles=(period+tile-1)/tile;
        const int workers=std::min(tiles,period>=65536?16:1);
        int ids[16];std::iota(ids,ids+workers,0);
        double peaks[16]={};
        auto emit=[&](int base,int len,double scale){
            int t=(base+period-total%period)%period;
            while(len){
                int count=std::min(len,period-t);
                auto dst=final+size_t(t)*stride;
                std::memcpy(dst,initial+size_t(base)*stride,size_t(count)*stride*sizeof(int16_t));
                for(int i=0;i<count;++i){
                    double x=kept[base+i]*scale;
                    int q=static_cast<int>(x);
                    double frac=x-q;
                    dst[i*stride+ch]=int16_t(q+(frac>=.5)-(frac<=-.5));
                }
                base+=count;len-=count;t=0;
            }
        };
        auto work=[&](int id){
            double peak=0;
            int last=std::min(period,(id+1)*tiles/workers*tile);
            for(int base=id*tiles/workers*tile;base<last;base+=tile){
                int len=std::min(tile,period-base);
                auto dst=kept.get()+base;
                std::fill_n(dst,len,0.);
                for(int i=0;i<no;i++){
                    auto b=outputs[i]+base;auto rot=weights[i];
                    if(simd&&len%4==0)combine(dst,b,period,len,rot);
                    else for(int t=0;t<len;t++)dst[t]+=rot[0]*b[t]+rot[1]*b[t+period];
                }
                for(int t=0;t<len;t++){
                    if(!std::isfinite(dst[t])){peaks[id]=-1;return;}
                    peak=std::max(peak,std::abs(dst[t]));
                }
                if(!analyze&&peak<32767.5)emit(base,len,1.);
            }
            peaks[id]=peak;
        };
        if(workers==1)work(0);
        else std::for_each(std::execution::par,ids,ids+workers,work);
        double endPeak=0;
        for(int i=0;i<workers;i++){
            if(peaks[i]<0)return -4;
            endPeak=std::max(endPeak,peaks[i]);
        }
        stats[5]=endPeak;
        if(endPeak>=32767.5&&!automatic)return -5;
        endScale=!analyze&&endPeak>=32767.5?32767./endPeak:1.;
        stats[4]=endScale;
        // In the rare limiting case rewrite the entire output with one common gain.
        if(endScale<1.)emit(0,period,endScale);
    }
    for(int t=0;t<gate;t++){
        double q=smooth(double(t)/gate);
        fixed[t]=initial[(t%period)*stride+ch]*(1-q);
        mix[t]*=q;
    }
    double sweepPeak=0.;
    int sweepWhere=0;
    bool fused=simd&&restore&&!analyze&&stride==2&&period%4==0&&gate%4==0&&
        emitSweep(out,initial,sum.data(),period,gate,sweep,ch,unit,drive,sweepPeak,sweepWhere);
    if(!fused)for(int t=0;t<sweep;t++)mix[gate+t]=sum[t]*unit;
    for(int t=gate+sweep;t<restoreStart;t++){
        double q=smooth(double(t-gate-sweep)/release);
        double x=kept[restore?t-gate-sweep:t%period];
        fixed[t-sweep]=x*endScale*q;
        mix[t]=(mix[t]+x)*(1-q);
    }
    for(int t=restoreStart;t<total;t++){
        double q=smooth(double(t-restoreStart)/gate);
        fixed[t-sweep]=kept[t-gate-sweep]*(1-q)+initial[(t%period)*stride+ch]*q;
        mix[t]=0.;
    }
    if(fused && release%4==0){
        double maximum=0;
        int position=0;
        if(transition(out,initial,fixed.data(),mix.data(),0,gate,period,ch,drive,maximum,position)){
            if(sweepPeak>maximum){maximum=sweepPeak;position=sweepWhere;}
            if(transition(out,initial,fixed.data()+gate,mix.data()+gate+sweep,gate+sweep,total,period,ch,drive,maximum,position)){
                stats[0]=maximum;stats[1]=drive;stats[2]=position;stats[3]=maximum;
                return 0;
            }
        }
    }
    // x(t) = fixed(t) + gain * mix(t). Intersect the allowed gain intervals.
    // One constant gain for all moving tones preserves their relative amplitudes.
    auto baseAt=[&](int t){return t<gate?fixed[t]:t>=gate+sweep?fixed[t-sweep]:0.;};
    double allowed=drive,raw=0,actual=0;
    int where=0;
    for(int t=0;t<total;++t){
        if(fused&&t==gate){
            if(sweepPeak>raw){raw=sweepPeak;where=sweepWhere;}
            t+=sweep-1;continue;
        }
        double base=baseAt(t),x=base+drive*mix[t];
        if(!std::isfinite(x)||(!analyze&&std::abs(base)>=32767.5))return -4;
        if(std::abs(x)>raw){raw=std::abs(x);where=t;}
        if(!analyze&&std::abs(x)>=32767.5){
            double limit=std::abs(base)>32767.?32767.499999:32767.;
            allowed=std::min(allowed,(std::copysign(limit,x)-base)/mix[t]);
        }
    }
    stats[0]=raw;stats[1]=allowed;stats[2]=where;
    if(analyze)return 0;
    if(allowed<=0||(!automatic&&raw>=32767.5))return -2;
    if(fused&&allowed!=drive){
        fused=false;
        for(int t=0;t<sweep;t++)mix[gate+t]=sum[t]*unit;
    }
    for(int t=0;t<total;++t){
        if(fused&&t==gate){
            actual=std::max(actual,sweepPeak);
            t+=sweep-1;continue;
        }
        double x=baseAt(t)+allowed*mix[t];
        if(!std::isfinite(x)||std::abs(x)>=32767.5)return -4;
        actual=std::max(actual,std::abs(x));
        for(int k=0;k<stride;++k)
            out[t*stride+k]=k==ch?int16_t(std::lround(x)):initial[(t%period)*stride+k];
    }
    stats[3]=actual;
    return 0;
} catch(...){return -3;}

// IEEE CRC-32, as used by zlib. Fold four independent 128-bit lanes, then
// finish the last block with the reflected polynomial. Never use CRC32C.
#include <intrin.h>
static inline __m128i fold128(__m128i x,__m128i k,__m128i next){
    return _mm_xor_si128(next,_mm_xor_si128(_mm_clmulepi64_si128(x,k,0),
                                            _mm_clmulepi64_si128(x,k,0x11)));
}
__declspec(noinline) static uint32_t foldCrc(const uint8_t* p,size_t n){
    const auto k4=_mm_set_epi64x(0x1c6e41596LL,0x154442bd4LL);
    const auto k1=_mm_set_epi64x(0xccaa009eLL,0x1751997d0LL);
    auto load=[](const uint8_t* q){return _mm_loadu_si128((const __m128i*)q);};
    auto a=_mm_xor_si128(load(p),_mm_cvtsi32_si128(-1));
    auto b=load(p+16),c=load(p+32),d=load(p+48);
    for(size_t i=64;i<n;i+=64){
        a=fold128(a,k4,load(p+i));
        b=fold128(b,k4,load(p+i+16));
        c=fold128(c,k4,load(p+i+32));
        d=fold128(d,k4,load(p+i+48));
    }
    a=fold128(fold128(fold128(a,k1,b),k1,c),k1,d);
    uint8_t tail[16];_mm_storeu_si128((__m128i*)tail,a);
    uint32_t crc=0;
    for(auto byte:tail){
        crc^=byte;
        for(int j=0;j<8;++j)crc=(crc>>1)^(0xedb88320u & (0u-(crc&1)));
    }
    return ~crc;
}
API crcWave(const uint8_t* p,size_t n,uint32_t* result){
    static const bool supported=[](){int regs[4];__cpuid(regs,1);return (regs[2]&2)!=0;}();
    if(!supported||n<64||n%64)return 0;
    *result=foldCrc(p,n);
    return 1;
}
