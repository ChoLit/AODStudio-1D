// Offline analysis of interleaved signed 16-bit samples. No driver dependencies.
#include <algorithm>
#include <cmath>
#include <complex>
#include <vector>
#include <cstdint>
using namespace std;
using Z=complex<double>;
extern "C" __declspec(dllexport) int analyze(const int16_t* data,int frames,int stride,int lane,
    int left,int right,int n,int cols,int rows,double low,double high,double scale,
    double* stats,double* traces,float* spectrum,int* bins) try {
    if(!data||stride<1||lane<0||lane>=stride||left<0||right>frames||right<=left||
       n<32||n>32768||(n&(n-1))||cols<1||rows<1||low<0||high>.5||low>=high)return 1;
    auto read=[&](int i){return int(data[size_t(i)*stride+lane]);};
    int count=right-left;
    double total=0;
    int peak=0,rails=0;
    for(int x=0;x<cols;x++){
        int a=left+int(int64_t(count)*x/cols),b=left+int(int64_t(count)*(x+1)/cols);
        double ss=0;
        int mn=32767,mx=-32768;
        for(int i=a;i<b;i++){
            int v=read(i);
            mn=min(mn,v);mx=max(mx,v);ss+=double(v)*v;
            rails+=(v==32767||v==-32768);
        }
        total+=ss;
        if(a==b){mn=mx=read(a);ss=double(mn)*mn;}
        peak=max(peak,max(abs(mn),abs(mx)));
        traces[3*x]=mn;traces[3*x+1]=mx;
        traces[3*x+2]=ss/max(1,b-a)*scale*scale/50000.;
    }
    stats[0]=peak;stats[1]=rails;stats[2]=sqrt(total/count)*scale;
    vector<Z> z(n),tw(n/2);
    vector<int> rev(n);
    vector<double> win(n);
    constexpr double tau=6.283185307179586;
    for(int i=0;i<n;i++){
        rev[i]=(rev[i>>1]>>1)|((i&1)?n/2:0);
        win[i]=.5-.5*cos(tau*i/n);
        if(i<n/2)tw[i]=polar(1.,-tau*i/n);
    }
    vector<double> mag(n/2+1);
    for(int x=0;x<cols;x++){
        int center=left+int((x+.5)*count/cols);
        int offset=clamp(center-n/2,0,max(0,frames-n));
        int used=min(n,frames),pad=(n-used)/2;
        double gain=0;
        for(int i=0;i<n;i++){
            bool valid=i>=pad&&i<pad+used;
            z[rev[i]]=valid?read(offset+i-pad)*win[i]:0.;
            if(valid)gain+=win[i];
        }
        for(int size=2;size<=n;size*=2)
            for(int j=0;j<n;j+=size)
                for(int k=0;k<size/2;k++){
                    auto a=z[j+k],b=z[j+k+size/2]*tw[k*(n/size)];
                    z[j+k]=a+b;z[j+k+size/2]=a-b;
                }
        for(int k=0;k<=n/2;k++)mag[k]=abs(z[k])*(k==0||k==n/2?1.:2.)/gain;
        for(int y=0;y<rows;y++){
            double l=(low+(high-low)*y/rows)*n,h=(low+(high-low)*(y+1)/rows)*n;
            int a=int(ceil(l)),b=min(n/2,int(ceil(h))-1);
            if(y==rows-1)b=int(floor(h+1e-10));
            if(b<a)a=b=int(round((l+h)*.5));
            int k=int(max_element(mag.begin()+a,mag.begin()+b+1)-mag.begin());
            int p=(rows-1-y)*cols+x;
            spectrum[p]=float(mag[k]);bins[p]=k;
        }
    }
    return 0;
}catch(...){return 2;}
