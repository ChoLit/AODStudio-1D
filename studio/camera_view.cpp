#include <algorithm>
#include <cstdint>
#include <cmath>

// Maximum inside each source footprint preserves narrow spots when downsampling.
extern "C" __declspec(dllexport) void render_camera(const void* pixels,int bytes,int w,int h,
    int dw,int dh,double low,double high,const uint8_t* colors,uint8_t* dest) {
    if (!pixels || !dest || !colors || w<=0 || h<=0 || dw<=0 || dh<=0 || !(high>low)) return;
    const auto* p16=static_cast<const uint16_t*>(pixels);
    const auto* p32=static_cast<const uint32_t*>(pixels);
    for (int j=0;j<dh;++j) {
        int y0=int(int64_t(j)*h/dh), y1=std::max(y0+1,int(int64_t(j+1)*h/dh));
        for (int i=0;i<dw;++i) {
            int x0=int(int64_t(i)*w/dw), x1=std::max(x0+1,int(int64_t(i+1)*w/dw));
            uint32_t peak=0;
            for(int y=y0;y<y1;++y) for(int x=x0;x<x1;++x) {
                auto k=int64_t(y)*w+x;
                peak=std::max(peak,bytes==2?uint32_t(p16[k]):p32[k]);
            }
            int k=int(std::clamp((peak-low)*255.0/(high-low),0.0,255.0));
            for(int c=0;c<3;++c)*dest++=colors[3*k+c];
        }
    }
}


extern "C" __declspec(dllexport) void collect_max(const uint16_t* src,uint16_t* dst,int n,int shift){
    for (int i=0;i<n;++i) dst[i]=std::max(dst[i],uint16_t(src[i]>>shift));
}

