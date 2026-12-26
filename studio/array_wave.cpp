#include <cmath>
#include <algorithm>
#include <numeric>
#include <cstdint>
#include <vector>

// Distinguish this ABI from cached kernels that leave stats unset on overflow.
extern "C" __declspec(dllexport) int multitone_stats_version() noexcept { return 1; }

extern "C" __declspec(dllexport) int multitone(int16_t* dest,int n,int channel,
    int count,const int* bins,const double* amp,const double* phase,double* stats,int stride) noexcept try {
    if(!dest || n<32 || n>20971520 || channel<0 || channel>=stride || stride>4 || count<1 || count>128)return -1;
    int g=n;
    for(int t=0;t<count;++t){
        if(bins[t]<=0 || bins[t]>=n/2)return -1;
        g=std::gcd(g,bins[t]);
    }
    int len=n/g;
    std::vector<double> x(len,0.);
    constexpr double tau=6.2831853071795864769;
    for(int t=0;t<count;++t){
        int k=bins[t]/g;
        double w=tau*k/len, sn=std::sin(w),cs=std::cos(w);
        double s=0,c=0;
        // Re-anchor the oscillator to bound roundoff independently of record length.
        for(int j=0;j<len;++j){
            if(!(j%1024)){
                double p=tau*((int64_t(j)*k)%len)/len+phase[t];
                s=std::sin(p); c=std::cos(p);
            }
            x[j]+=amp[t]*s;
            double old=s;
            s=s*cs+c*sn; c=c*cs-old*sn;
        }
    }
    double sum=0,peak=0;
    for(int j=0;j<len;++j){
        if(!std::isfinite(x[j]))return -4;
        if(std::abs(x[j])>=32767.5){
            // Only scan the rest of the period on the error path.
            for(int i=j;i<len;++i){
                if(!std::isfinite(x[i]))return -4;
                peak=std::max(peak,std::abs(x[i]));
            }
            stats[0]=peak;
            return -2;
        }
        int16_t v=int16_t(std::lround(x[j]));
        peak=std::max(peak,std::abs(double(v))); sum+=double(v)*v;
        dest[stride*j+channel]=v;
    }
    for(int j=len;j<n;j++)dest[stride*j+channel]=dest[stride*(j-len)+channel];
    stats[0]=peak;stats[1]=std::sqrt(sum/len);
    return peak>0?0:-3;
} catch(...){return -1;}


#include <complex>
// Optional preview only. Hann-windowed 524288-point FFT, positive spectrum.
extern "C" __declspec(dllexport) int spectrum(const int16_t* data,int ch,double* result,int stride,int frames) noexcept try {
    if(!data || !result || ch<0 || ch>=stride || stride>4 || frames<=0)return -1;
    constexpr int n=524288;
    constexpr double tau=6.2831853071795864769;
    using C=std::complex<double>;
    std::vector<C> a(n);
    for(int i=0,j=0;i<n;i++){
        a[j]=double(data[stride*(i%frames)+ch])*(.5-.5*std::cos(tau*i/n));
        int bit=n>>1;
        while(bit && (j&bit)){j^=bit;bit>>=1;}
        j^=bit;
    }
    for(int m=2;m<=n;m*=2){
        C r=std::polar(1.,-tau/m);
        for(int j=0;j<n;j+=m){
            C z=1.;
            for(int k=0;k<m/2;k++,z*=r){
                C u=a[j+k],v=z*a[j+k+m/2];
                a[j+k]=u+v;a[j+k+m/2]=u-v;
            }
        }
    }
    for(int k=0;k<n/2;k++)result[k]=std::abs(a[k])*4/n;
    return 0;
} catch(...){return -1;}
