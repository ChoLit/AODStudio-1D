#include <cstdint>
#include <algorithm>
extern "C" __declspec(dllexport) int accumulate14(const uint16_t* src, uint32_t* total, int n, int shift){
    int top=0;
    for(int i=0;i<n;++i){
        int value=src[i]>>shift;
        total[i]+=value;
        top=std::max(top,value);
    }
    return top;
}
extern "C" __declspec(dllexport) void mean16(const uint32_t* total,uint16_t* dest,int n,int count){
    for(int i=0;i<n;++i)dest[i]=uint16_t((total[i]+count/2)/count);
}
extern "C" __declspec(dllexport) int locate(const uint32_t* z,int w,int h,int x,int y,int r){
    if(x<=r || y<=r || x+r>=w-1 || y+r>=h-1)return -1;
    int best=-1;
    uint32_t level=0;
    for(int j=y-r;j<=y+r;++j)for(int i=x-r;i<=x+r;++i){
        int k=j*w+i;
        uint32_t v=0;
        for(int d=-w;d<=w;d+=w)v+=z[k+d-1]+z[k+d]+z[k+d+1];
        if(v>level){best=k;level=v;}
    }
    return best;
}
extern "C" __declspec(dllexport) void preview(const uint32_t* z, int w,int x0,int y0,int n,int side,int low,int high,const uint8_t* palette,uint8_t* dest){
    for(int j=0;j<side;j++){
        const int y1=y0+j*920/side, y2=y0+(j+1)*920/side;
        for(int i=0;i<side;i++){
            const int x1=x0+i*920/side, x2=x0+(i+1)*920/side;
            int value=0;
            for(int y=y1;y<y2;++y)for(int x=x1;x<x2;++x)
                value=std::max(value,int(z[y*w+x]));
            const int k=std::clamp(((value-low*n)*255)/((high-low)*n),0,255);
            for(int c=0;c<3;++c)dest[3*(j*side+i)+c]=palette[3*k+c];
        }
    }
}

#include <cmath>
#include <vector>
// 24 us at 512 MS/s, 2 us zero guard and 2 us cosine ramp on both sides.
extern "C" __declspec(dllexport) int raster(int16_t* dest, int rows, int columns, const double* hz0, const double* hz1,
 const double* a0, const double* a1, const double* limits, double* report) noexcept try{
    constexpr int N=12288;
    constexpr double pi=3.141592653589793;
    if(rows!=184 || columns!=184)return -1;
    std::vector<double> v(rows*N),env(N);
    for(int i=0;i<N;i++){
        double q=std::clamp((std::min(i,N-1-i)-1024)/1024.,0.,1.);
        env[i]=.5-.5*std::cos(pi*q);
    }
    for(int ch=0;ch<2;ch++){
        std::fill(v.begin(),v.end(),0.);
        double peak=0,worst=0;
        for(int row=0;row<rows;row++){
            double* line=v.data()+row*N;
            int cnt=0;
            for(int j=0;j<columns;j++)cnt+=a1[row*columns+j]>0;
            if(!cnt)continue;
            int k=0;
            for(int j=0;j<(ch?columns:1);j++){
                const double amp=ch?a1[row*columns+j]:a0[row];
                if(amp<=0)continue;
                const double f=ch?hz1[j]:hz0[row];
                if(!(0<f && f<200e6))return -2;
                const double phase=ch?-pi*k*(k-1)/cnt:0.;
                k++;
                const double step=2*pi*f/512e6;
                double s=amp*std::sin(phase),c=amp*std::cos(phase),sn=std::sin(step),cs=std::cos(step);
                for(int i=0;i<N;i++){
                    line[i]+=s;
                    const double a=s;
                    s=cs*s+sn*c;c=cs*c-sn*a;
                }
            }
            double power=0;
            for(int i=0;i<N;i++){
                line[i]*=env[i]; peak=std::max(peak,std::abs(line[i]));
                power+=line[i]*line[i];
            }
            worst=std::max(worst,std::sqrt(power/N));
        }
        if(!(peak>0 && worst>0))return -3;
        const double scale=std::min((limits[2*ch]-2)/peak,(limits[2*ch+1]-1)/worst);
        double ss=0,mx=0;
        for(int i=0;i<N*rows;i++){
            double code=std::round(v[i]*scale);
            if(!std::isfinite(code)||std::abs(code)>limits[2*ch])return -4;
            dest[4*i+ch]=int16_t(code);
            ss+=code*code;mx=std::max(mx,std::abs(code));
        }
        report[3*ch]=mx;report[3*ch+1]=std::sqrt(ss/(rows*N));report[3*ch+2]=scale;
    }
    return 0;
}catch(...){return -5;}

extern "C" __declspec(dllexport) int candidates(const uint32_t* z,int w,int h,int r,int threshold,int* out,int cap) noexcept try {
    std::vector<uint32_t> v(w*h,0);
    for(int y=2;y<h-2;++y)for(int x=2;x<w-2;++x){
        int k=y*w+x;
        uint32_t value=0;
        for(int u=-2;u<=2;u++)for(int t=-2;t<=2;t++)value+=z[k+u*w+t];
        v[k]=value;
    }
    int n=0;
    for(int y=r;y<h-r;++y)for(int x=r;x<w-r;++x){
        int k=y*w+x;
        if(v[k]<=uint32_t(threshold)*25)continue;
        bool peak=true;
        for(int u=-r;u<=r && peak;u++)for(int t=-r;t<=r;t++){
            int j=k+u*w+t;
            if(v[j]>v[k] || (v[j]==v[k] && j<k)){peak=false;break;}
        }
        if(peak){
            if(n==cap)return -1;
            out[n++]=k;
        }
    }
    return n;
}catch(...){return -1;}
