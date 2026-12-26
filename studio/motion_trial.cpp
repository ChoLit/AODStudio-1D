// Single-shot renderer. No driver access. Frequencies in cycles/sample.
#include <cmath>
#include <algorithm>
#include <cstdint>
static constexpr double tau=6.2831853071795864769;
static double s5(double u){return u*u*u*(10+u*(-15+6*u));}
static double shape(int k,double u,double r){
    double v=1-u;
    switch(k){
    case 0:return s5(u);
    case 1:return u*u*(3-2*u);
    case 2:return u;
    case 3:return u<r?u*u/(2*r*(1-r)):u>1-r?1-v*v/(2*r*(1-r)):(u-r/2)/(1-r);
    case 4:return .5-.5*std::cos(tau*.5*u);
    case 5:return .5-.5*std::tanh(2*std::cos(tau*.5*u))/std::tanh(2.);
    default:return .5-.5*std::erf(2*std::cos(tau*.5*u))/std::erf(2.);
    }
}
static double amplitude(const double* tbl,int n,double f){
    int a=0,b=n-1;
    while(b>a+1){int mid=(a+b)/2;if(tbl[2*mid]<f)a=mid;else b=mid;}
    double w=std::clamp((f-tbl[2*a])/(tbl[2*b]-tbl[2*a]),0.,1.);
    return tbl[2*a+1]+w*(tbl[2*b+1]-tbl[2*a+1]);
}
// tones: source f, target f, starting phase, destination phase, wrapped correction.
// A null end means recover the exact S0. Otherwise synthesize a full periodic S2.
extern "C" __declspec(dllexport) int render(const int16_t* initial,int16_t* out,int16_t* end,
    int width,int lane,int period,int gate,int wait,int sweep,int release,int pad,
    int kind,double ramp,const double* tones,int count,const double* table,int size,
    double gain,double ceiling,double* stats,double* trace,int points){
    if(!initial||!out||!tones||!table||!trace||!stats||period<192||sweep<32||count<1||
       size<2||lane<0||lane>=width||width>4||points<2||kind<0||kind>6)return -1;
    const int start=gate+wait,stop=start+sweep,total=stop+release+pad;
    double cum=0,peak=0,finalPeak=0,maxV=0,maxA=0,prev[128]={},velocity[128]={};
    if(count>128)return -1;
    int sample=0;
    for(int t=0;t<total+(end?period:0);++t){
        int pos=t%period;
        int16_t* dst=t<total?out+t*width:end+(t-total)*width;
        for(int j=0;j<width;j++)dst[j]=initial[pos*width+j];
        if(!end&&t>=stop)dst[lane]=initial[((t-total)%period+period)%period*width+lane];
        if(!end&&t>=stop+release)continue;
        int i=t-start;
        bool moving=i>=0&&t<stop;
        double q=t<gate?s5(double(t)/gate):(!end&&t>=stop?1-s5(double(t-stop)/release):1);
        double u=double(i)/sweep,step=moving?shape(kind,double(i)/(sweep-1),ramp):0;
        double close=moving?s5(u):0,dclose=moving?s5(double(i+1)/sweep)-close:0;
        double mix=0,previous=0;
        bool record=moving&&sample<points&&i==int(int64_t(sample)*(sweep-1)/(points-1));
        for(int j=0;j<count;j++){
            const double* a=tones+5*j;
            double df=a[1]-a[0],ph=a[2]+t*a[0],f=a[0];
            if(moving){
                ph+=df*cum-a[4]*close;
                f+=df*step-a[4]*dclose;
                if(!(f>0&&f<=ceiling)||f<=previous)return -2;
                previous=f;
                double v=f-(i?prev[j]:a[0]);
                maxV=std::max(maxV,std::abs(v));
                maxA=std::max(maxA,std::abs(v-velocity[j]));
                if(i==sweep-1){
                    maxV=std::max(maxV,std::abs(a[1]-f));
                    maxA=std::max({maxA,std::abs(a[1]-f-v),std::abs(a[1]-f)});
                }
                prev[j]=f;velocity[j]=v;
            }else if(t>=stop){
                ph=a[3]+(t-total)*a[1];f=a[1];
            }
            double amp=gain*amplitude(table,size,f);
            if(record){trace[2*(sample*count+j)]=f;trace[2*(sample*count+j)+1]=amp;}
            mix+=amp*std::sin(tau*ph);
        }
        if(record)++sample;
        if(moving)cum+=step;
        double x=dst[lane]*(1-q)+mix*q;
        if(!std::isfinite(x)||std::abs(x)>=32767.5){stats[0]=t;stats[1]=x;return -3;}
        dst[lane]=int16_t(std::lround(x));
        double& top=t<total?peak:finalPeak;
        if(std::abs(x)>top){top=std::abs(x);if(t<total)stats[2]=t;}
    }
    stats[0]=peak;stats[1]=finalPeak;stats[3]=maxV;stats[4]=maxA;
    return sample==points?0:-4;
}

extern "C" __declspec(dllexport) int trialProfile(double* cumulative,int n,int k,double r){
    if(!cumulative||n<2||k<5||k>6)return -1;
    cumulative[0]=0;
    for(int i=0;i<n;i++)cumulative[i+1]=cumulative[i]+shape(k,double(i)/(n-1),r);
    return 0;
}
