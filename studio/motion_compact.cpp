// v2 compact table. Freq is cycles/sample, phase is cycles. The next S0 starts
// at sample zero. The stationary lanes determine any required static tail.
#include "move16.cpp"
API calibratedTrajectory(int16_t* dst,int gate,int m,const double* cum,
    const double* a,const double* b,double unit,const double* table,int n,int tail){
    if(!dst||!cum||!table||m<2||n<2||!(unit>0))return -1;
    double df=b[0]-a[0], start=a[2]+gate*a[0];
    double delta=std::remainder(start+m*a[0]+df*cum[m]-b[2]+tail*b[0],1.);
    int k=0;
    for(int t=0;t<m;++t){
        double u=double(t)/m;
        double ph=start+a[0]*t+df*cum[t]-delta*smooth(u);
        // Use the phase increment of the actual corrected sweep for calibration.
        double f=a[0]+df*(cum[t+1]-cum[t])-delta*(smooth(double(t+1)/m)-smooth(u));
        if(t==0)f=a[0];
        if(t==m-1)f=b[0];
        while(k+2<n && table[2*k+2]<f)++k;
        while(k>0 && table[2*k]>f)--k;
        double w=std::clamp((f-table[2*k])/(table[2*k+2]-table[2*k]),0.,1.);
        double amp=table[2*k+1]+w*(table[2*k+3]-table[2*k+1]);
        double x=(amp/unit)*std::sin(tau*ph);
        if(!std::isfinite(x)||std::abs(x)>=32767.5)return -1;
        dst[t]=int16_t(std::lround(x));
    }
    return 0;
}
API edgeSamples(float* dst,int g,int r,int pad,const double* tone){
    for(int k=0;k<g+r;k++){
        int t=k<g?k:k-g-r-pad;
        dst[k]=float(tone[1]*std::sin(tau*(tone[2]+tone[0]*t)));
    }
    return 0;
}
// Same calling convention as assemble. No per-site static-period buffers.
// Only edge samples and a one-double padding descriptor are needed.
API assembleCompact(int16_t* out,int16_t*,const int16_t* initial,const float* edges,
        const int16_t* library,const double* layout,const int* dest,double* stats,
        int period,int width,int ch,int n,int g,int m,int r,double unit,double drive,int flags) noexcept try {
    bool measure=(flags&3)==2;
    if(!layout||!initial||!library||!dest||!stats||(!measure&&!out)||period<32||period%32||
       n<1||n>128||width<1||width>4||ch<0||ch>=width||g<0||r<0||m<32||
       (g|r|m)%32||((g||r)&&!edges)||!(unit>0)||!(drive>0&&drive<=1))return -1;
    const int pad=int(layout[0]);
    if(pad<0||pad>=period)return -1;
    const int16_t* rows[128];
    int count=0;
    static thread_local std::vector<double> mix,base;
    static thread_local std::vector<int32_t> sum;
    mix.assign(g+r,0.);base.resize(g+r);sum.resize(m);
    bool simd=IsProcessorFeaturePresent(40)!=0;
    for(int i=0;i<n;i++){
        int j=dest[i];
        if(j==-1)continue;
        if(j<0||j>=n)return -1;
        rows[count++]=library+(size_t(i)*n+j)*m;
        if(g)addWindow(mix.data(),edges+size_t(i)*(g+r),0,g,g,simd);
        if(r)addWindow(mix.data()+g,edges+size_t(j)*(g+r)+g,0,r,r,simd);
    }
    if(!count)return -1;
    if(simd)sumPairs(sum.data(),rows,count,m);
    else{
        std::fill(sum.begin(),sum.end(),0);
        for(int i=0;i<count;i++)for(int k=0;k<m;k++)sum[k]+=rows[i][k];
    }
    double raw=0.,allowed=drive,peak=0.;
    int where=0;
    auto bound=[&](double fixed,double variable,int t){
        double x=fixed+drive*variable;
        if(std::abs(x)>raw){raw=std::abs(x);where=t;}
        if(std::abs(x)>=32767.5&&variable!=0.)
            allowed=std::min(allowed,(std::copysign(32767.,x)-fixed)/variable);
    };
    for(int k=0;k<g+r;k++){
        bool rise=k<g;
        int pos=rise?k%period:(period-((r+pad-(k-g))%period))%period;
        double q=rise?smooth(double(k)/g):1.-smooth(double(k-g)/r);
        base[k]=initial[pos*width+ch]*(1.-q);
        mix[k]*=q;
        bound(base[k],mix[k],rise?k:m+k);
    }
    double sweepPeak=0.;int sw=0;
    bool emitted=!measure&&simd&&width==2&&emitSweep(out,initial,sum.data(),period,g,m,ch,unit,drive,sweepPeak,sw);
    if(emitted){
        if(sweepPeak>raw){raw=sweepPeak;where=sw;}
    }else for(int i=0;i<m;i++)bound(0.,sum[i]*unit,g+i);
    stats[0]=raw;stats[1]=allowed;stats[2]=where;stats[4]=1.;stats[5]=0.;stats[6]=simd;
    if(measure)return 0;
    if(!(allowed>0)||(!(flags&1)&&raw>=32767.5))return -2;
    auto emit=[&](int t,double x){
        if(!std::isfinite(x)||std::abs(x)>=32767.5)return false;
        peak=std::max(peak,std::abs(x));
        for(int j=0;j<width;j++)out[t*width+j]=j==ch?int16_t(std::lround(x)):initial[(t%period)*width+j];
        return true;
    };
    for(int k=0;k<g+r;k++)if(!emit(k<g?k:m+k,base[k]+allowed*mix[k]))return -2;
    if(emitted&&allowed==drive)peak=std::max(peak,sweepPeak);
    else for(int i=0;i<m;i++)if(!emit(g+i,sum[i]*unit*allowed))return -2;
    stats[3]=peak;
    return 0;
}catch(...){return -3;}
