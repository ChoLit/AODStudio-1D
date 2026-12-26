#include <cmath>
#include <algorithm>
#include <numeric>
#include <vector>
#include <cstdint>
#include <limits>

// One fundamental period contains every distinct sample in the AWG loop.
using Progress=int(*)(int,int);
constexpr double tau=6.283185307179586476925;
struct Search {
    int length;
    std::vector<double> mix,s,c;
    explicit Search(int n):length(n),mix(n),s(n),c(n){}
    void basis(int bin,double amp){
        double w=tau*bin/length,sn=std::sin(w),cs=std::cos(w),a=0,b=0;
        for(int j=0;j<length;++j){
            if(!(j%1024)){
                double p=tau*((int64_t(j)*bin)%length)/length;
                a=amp*std::sin(p);b=amp*std::cos(p);
            }
            s[j]=a;c[j]=b;
            double old=a;
            a=a*cs+b*sn;b=b*cs-old*sn;
        }
    }
    void add(double phase,double sign=1.){
        const double a=sign*std::cos(phase),b=sign*std::sin(phase);
        for(int j=0;j<length;++j)mix[j]+=a*s[j]+b*c[j];
    }
    double peak() const {
        double v=0;
        for(double x:mix)v=std::max(v,std::abs(x));
        return v;
    }
    // Evaluate candidates exactly, stopping when a sample already rules one out.
    double score(double phase,bool positive,double limit,int& hot) const {
        const double a=std::cos(phase),b=std::sin(phase);
        double q=mix[hot]+a*s[hot]+b*c[hot];
        if((positive?q:std::abs(q))>=limit)return limit;
        double v=0;
        for(int j=0;j<length;++j){
            double z=mix[j]+a*s[j]+b*c[j];
            if(!positive)z=std::abs(z);
            if(z>=limit){hot=j;return limit;}
            if(z>v){v=z;hot=j;}
        }
        return v;
    }
};

// mode 0 evaluates the supplied phases, 1 minimises |peak|, 2 follows calData1.m.
extern "C" __declspec(dllexport) int phase_search(int frames,int n,const int* bins,
    const double* amps,double* phase,int mode,int sweeps,double* stats,Progress progress) noexcept try {
    if(!bins||!amps||!phase||!stats||!progress||frames<32||frames>20971520||
       n<1||n>128||mode<0||mode>2||sweeps<1||sweeps>20)return -1;
    int g=frames;
    double power=0;
    for(int i=0;i<n;++i){
        if(bins[i]<=0||bins[i]>=frames/2||!std::isfinite(amps[i])||
           amps[i]<0||amps[i]>131068||!std::isfinite(phase[i]))return -1;
        for(int j=0;j<i;++j)if(bins[j]==bins[i])return -1;
        g=std::gcd(g,bins[i]);power+=amps[i]*amps[i]*.5;
    }
    if(!power)return -1;
    Search a(frames/g);
    std::vector<double> original(phase,phase+n);
    int steps=mode==1?sweeps:(mode==2?1:0);
    const int total=n*(steps+1);
    for(int i=0;i<n;++i){
        if(progress(i,total))return 1;
        a.basis(bins[i]/g,amps[i]);a.add(phase[i]);
    }
    stats[0]=a.peak();stats[1]=stats[0];stats[2]=std::sqrt(power);
    if(!mode)return 0;
    const bool legacy=mode==2;
    if(legacy)std::fill(a.mix.begin(),a.mix.end(),0.);
    int hot=0;
    for(int pass=0;pass<steps;++pass){
        for(int i=0;i<n;++i){
            if(progress(n*(pass+1)+i,total))return 1;
            if(!amps[i])continue;
            a.basis(bins[i]/g,amps[i]);
            if(!legacy)a.add(phase[i],-1.);
            double chosen=legacy?0.:phase[i];
            double best=a.score(chosen,legacy,std::numeric_limits<double>::infinity(),hot);
            auto consider=[&](double p){
                double v=a.score(p,legacy,best,hot);
                if(v<best-1e-11*stats[2]){best=v;chosen=p;}
            };
            if(legacy){
                if(i>=2)for(int j=1;j<=628;++j){
                    if(!(j%32)&&progress(n+i,total))return 1;
                    consider(j*.01);
                }
            }else{
                double step=tau/32;
                for(int j=0;j<32;++j)consider(j*step);
                for(int j=0;j<8;++j){
                    double center=chosen;step*=.5;
                    consider(center-step);consider(center+step);
                }
            }
            phase[i]=chosen;a.add(chosen);
        }
    }
    stats[1]=a.peak();
    if(!legacy && stats[1]>=stats[0]-1e-10*stats[2]){
        std::copy(original.begin(),original.end(),phase);stats[1]=stats[0];
    }
    return 0;
} catch(...){return -2;}

