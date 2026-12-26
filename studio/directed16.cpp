// Offline-only directed transport. All phases are radians on the static clock.
#include <cmath>
#include <algorithm>
#include <vector>
#include <cstdint>
constexpr double tau=6.2831853071795864769;
static double S(double u){return u*u*u*(10+u*(-15+6*u));}
struct Tone {double f,a,p;}; // cycles per sample, DAC, radians
static int render(int16_t* out,const int16_t* base,
    const int16_t* initial,const int16_t* final,const Tone* src,const Tone* dst,
    const double* cum,int count,int n,int period,int width,int channel,int gate,int m,
    double gain,double ceiling,bool whole) try {
    if(!out||!base||!dst||count<1||period<1||n%period||channel<0||channel>=width||
       (m&&(!src||!initial||!final||!cum||gate<0||m<2||2*gate+m>n)))return -1;
    int peak=0;
    const int active=m?2*gate+m:n;
    std::vector<double> sum(active),previous(m);
    for(int i=0;i<count;i++){
        auto b=dst[i];
        if(!m){
            for(int t=0;t<n;t++)sum[t]+=b.a*std::sin(b.p+tau*b.f*t);
            continue;
        }
        auto a=src[i];
        for(int t=0;t<gate;t++){
            sum[t]+=a.a*std::sin(a.p+tau*a.f*t);
            int k=gate+m+t;
            sum[k]+=b.a*std::sin(b.p+tau*b.f*k);
        }
        double df=b.f-a.f;
        double error=std::remainder(a.p-b.p+tau*df*(cum[m]-gate-m),tau);
        for(int j=0;j<m;j++){
            double inst=a.f+df*(cum[j+1]-cum[j])-error/tau*(S(double(j+1)/m)-S(double(j)/m));
            if(!std::isfinite(inst)||inst<=0||inst>=.5||inst>ceiling+1e-14||(i&&inst<=previous[j]))return -4;
            previous[j]=inst;
            double phase=a.p+tau*(a.f*(gate+j)+df*cum[j])-error*S(double(j)/m);
            double u=double(j)/(m-1);
            double amp=a.a+(b.a-a.a)*(whole?S(u):u);
            sum[gate+j]+=amp*std::sin(phase);
        }
    }
    for(int t=0;t<n;t++){
        int k=(t%period)*width;
        if(!whole)for(int c=0;c<width;c++)out[t*width+c]=base[k+c];
        double y;
        if(whole && (!m || t==0))y=initial[k+channel];
        else if(!m)y=sum[t];
        else if(t>=active)y=final[k+channel];
        else{
            y=sum[t]*gain;
            if(t<gate)y=initial[k+channel]+(y-initial[k+channel])*S(double(t)/gate);
            if(t>=gate+m)y+=(final[k+channel]-y)*S(double(t-gate-m)/gate);
        }
        if(!std::isfinite(y)||std::abs(y)>=32767.5)return -2;
        int q=int(std::lround(y));
        peak=std::max(peak,std::abs(q));
        out[t*width+channel]=int16_t(q);
    }
    return peak;
} catch(...){return -3;}

extern "C" __declspec(dllexport) int synth(int16_t* out,const int16_t* base,
    const int16_t* initial,const int16_t* final,const Tone* src,const Tone* dst,
    const double* cum,int count,int n,int period,int width,int channel,int gate,int m,double gain) {
    return render(out,base,initial,final,src,dst,cum,count,n,period,width,channel,gate,m,gain,.5,false);
}

// Each lane shares the same sweep clock. Preserve an unchanged lane bit-for-bit.
extern "C" __declspec(dllexport) int full_lane(int16_t* out,const int16_t* initial,
    const int16_t* final,const Tone* src,const Tone* dst,const double* cum,
    int count,int n,int period,int width,int channel,int m,double ceiling) {
    if(!initial||!final||!std::isfinite(ceiling)||ceiling<=0)return -1;
    return render(out,initial,initial,final,src,dst,cum,count,n,period,width,channel,0,m,1.,ceiling,true);
}
