#pragma once
// HB_new only: the object search turns the waist while the walking policy stands. Explicit environment opt-in
// (P4_WAIST_PORT); loopback only; unset = this class does nothing.
// Packet, little endian: uint32 magic 0x31545357, uint32 seq, float absolute waist yaw rad (sign of the measured
// waist_yaw), uint32 enable. The sender repeats it at 20 Hz or more.
// The owner moves the waist itself (limited speed and acceleration) and every end of a command ramps back to 0 here.
// Only Drop() (E-stop, DISARMED, any state but LOCOMOTION) gives the joint back at once.
#include <arpa/inet.h>
#include <sys/socket.h>
#include <unistd.h>
#include <algorithm>
#include <cmath>
#include <cstdint>
#include <cstdlib>
#include <iostream>

class WaistYawReceiver {
public:
    struct Packet {uint32_t magic,seq;float yaw;uint32_t enable;};
    static_assert(sizeof(Packet)==16,"packet size");
    static constexpr uint32_t kMagic=0x31545357;
    static constexpr float kMaxYawRad=1.6580628f;       // 95 deg
    static constexpr float kMaxSpeedRadS=1.5f;
    static constexpr float kMaxAccelRadS2=3.0f;
    static constexpr float kTimeoutS=0.3f;
    static constexpr float kReleaseRad=0.0872665f;      // 5 deg
    static constexpr float kStuckReleaseRad=0.1745329f; // 10 deg, accepted after kStuckS at command 0
    static constexpr float kStuckS=2.0f;

    ~WaistYawReceiver(){if(fd_>=0)::close(fd_);}

    bool Owned() const {return owned_;}
    bool Wanted() const {return enable_ && !latched_;}
    float Target() const {return pos_;}

    // Once per control tick of the policy. measured: waist yaw now. may_start: standing, zero velocity command and a
    // policy that can have the waist hidden from it. abort: the operator or another motion wants the robot; the sender
    // must then send enable=0 (or stay silent for kTimeoutS) before it is accepted again.
    bool Update(float measured,bool may_start,bool abort,float dt) {
        if(!Open())return false;
        age_+=dt;
        Drain();
        if(age_>=kTimeoutS){have_=false;enable_=false;latched_=false;}
        if(abort){
            if(owned_ && !latched_)std::cout<<"[Waist] abort -> back to 0\n";
            latched_=true;
        }
        const bool wanted=enable_ && !latched_;
        if(!owned_){
            if(!wanted || !may_start || !std::isfinite(measured))return false;
            owned_=true;pos_=measured;vel_=0.f;home_s_=0.f;
            std::cout<<"[Waist] search owns waist yaw\n";
        }
        Step(wanted?yaw_:0.f,dt);
        home_s_=(!wanted && pos_==0.f && vel_==0.f)?home_s_+dt:0.f;
        if(home_s_>0.f && (std::abs(measured)<kReleaseRad ||
                           (home_s_>=kStuckS && std::abs(measured)<kStuckReleaseRad))){
            owned_=false;
            std::cout<<"[Waist] released to the policy\n";
        }
        return owned_;
    }

    // Gives the joint up in this tick and forgets everything received, including packets still queued in the socket.
    void Drop() {
        if(!Open())return;
        if(owned_)std::cout<<"[Waist] dropped\n";
        owned_=false;pos_=vel_=home_s_=0.f;
        Drain();
        have_=enable_=false;latched_=true;age_=0.f;
    }

private:
    bool Open() {
        if(!initialized_){
            initialized_=true;const char* value=std::getenv("P4_WAIST_PORT");
            if(!value)return false;
            char* end=nullptr;const long port=std::strtol(value,&end,10);
            sockaddr_in addr{};addr.sin_family=AF_INET;addr.sin_addr.s_addr=htonl(INADDR_LOOPBACK);
            addr.sin_port=htons(static_cast<uint16_t>(port));
            if(!*end && port>=1024 && port<=65535){
                fd_=::socket(AF_INET,SOCK_DGRAM|SOCK_NONBLOCK|SOCK_CLOEXEC,0);
                if(fd_>=0 && ::bind(fd_,reinterpret_cast<sockaddr*>(&addr),sizeof(addr))<0){::close(fd_);fd_=-1;}
            }
            // An optional feature must not stop the motor owner: stay off and say so.
            if(fd_<0)std::cerr<<"[Waist] P4_WAIST_PORT="<<value<<" unusable; waist turn is off\n";
        }
        return fd_>=0;
    }

    void Drain() {
        for(int i=0;i<64;++i){
            Packet p{};sockaddr_in src{};socklen_t len=sizeof(src);
            const auto n=::recvfrom(fd_,&p,sizeof(p),MSG_TRUNC,reinterpret_cast<sockaddr*>(&src),&len);
            if(n<0)break;
            if(n!=static_cast<ssize_t>(sizeof(p)) || ntohl(src.sin_addr.s_addr)!=INADDR_LOOPBACK ||
               p.magic!=kMagic || p.enable>1 || !std::isfinite(p.yaw))continue;
            if(have_ && static_cast<int32_t>(p.seq-seq_)<=0)continue;
            seq_=p.seq;have_=true;age_=0.f;enable_=p.enable==1;
            yaw_=std::clamp(p.yaw,-kMaxYawRad,kMaxYawRad);
            if(!enable_)latched_=false;
        }
    }

    // Accelerate towards the target and brake so as to stop on it: square-root braking far away, linear near it.
    void Step(float target,float dt) {
        const float error=target-pos_,away=std::abs(error),dv=kMaxAccelRadS2*dt;
        const float speed=std::min({kMaxSpeedRadS,std::sqrt(1.8f*kMaxAccelRadS2*away),20.f*away});
        vel_+=std::clamp(std::copysign(speed,error)-vel_,-dv,dv);
        pos_+=vel_*dt;
        if(std::abs(target-pos_)<=1e-5f && std::abs(vel_)<=dv){pos_=target;vel_=0.f;}
        pos_=std::clamp(pos_,-kMaxYawRad,kMaxYawRad);
    }

    bool initialized_=false,have_=false,enable_=false,latched_=false,owned_=false;
    int fd_=-1;
    uint32_t seq_=0;
    float yaw_=0.f,age_=0.f,pos_=0.f,vel_=0.f,home_s_=0.f;
};
