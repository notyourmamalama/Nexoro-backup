/** GLSL of the Nexoro opening animation: the clouds, then the wordmark set between their two layers. */

/** Low resolution: ray-marched clouds, split into what is behind and in front of the wordmark. */
export const CLOUDS = `#version 300 es
precision highp float; precision highp sampler3D;
uniform vec2 res; uniform float t, part; uniform sampler3D noise;
layout(location=0) out vec4 back; layout(location=1) out vec4 front;
const float F=1.3, HORIZON=.31, PLANE=4.;
const vec3 SUN=normalize(vec3(.62,.62,-.35));

float puff(vec3 p, vec3 c, vec3 r){ return 1.-length((p-c)/r); }
float drift(float x, float edge){ return mod(x+edge,2.*edge)-edge; } // out on one side, back in on the other, both out of sight
float shape(vec3 p){
  float d=(-.86-p.y)*.95+.20*sin(p.x*.62+p.z*.45+2.2)+.10*sin(p.x*1.7-p.z*.9);  // the cloud sea
  float a=res.x/res.y;
  d=max(d, 1.25*puff(p, vec3(-.06,.02-1.95*part,3.0), vec3(2.12,1.10,.80))); // the bank hiding the wordmark
  d=max(d, 1.1*puff(p, vec3(drift(-3.15*a+.05*t,3.1*a+4.),3.55,8.), vec3(2.3,.62,1.2)));
  d=max(d, 1.1*puff(p, vec3(drift(max(3.75*a,3.3)+.04*t,3.8*a+4.),1.35,9.), vec3(2.3,.75,1.3)));
  return d;
}
float density(vec3 p, float s){
  vec3 q=p*.21+vec3(-.020*t,-.006*t,.004*t);
  float n=textureLod(noise,q,0.).r*.60+textureLod(noise,q*2.9+.37,0.).r*.24+textureLod(noise,q*7.3+.11,0.).r*.11+textureLod(noise,q*17.+.53,0.).r*.05;
  return s+(n-.52)*1.75;
}
vec3 sky(vec2 p){
  float y=p.y;
  vec3 c=mix(vec3(.335,.575,.840),vec3(.240,.475,.775),smoothstep(-.05,.52,y));
  c=mix(c,vec3(.70,.86,.97),smoothstep(-.17,-.42,y));
  vec2 s=p-vec2(.40*res.x/res.y,.40);
  float g=length(s);
  c=1.-(1.-c)*(1.-vec3(.86,.97,1.)*.40*exp(-g*3.))*(1.-vec3(1.,.96,.88)*(.58*exp(-g*g*24.)+.42*exp(-g*g*110.)));                 // soft sun
  float w=texture(noise,vec3(p.x*.32-.006*t,p.y*1.5+p.x*.22,.3)).r*.6+texture(noise,vec3(p.x*.9-.010*t,p.y*3.6,.7)).r*.4;
  return mix(c,vec3(.93,.97,1.),.34*smoothstep(.55,.85,w)*smoothstep(.10,.42,y)); // high cirrus
}
void main(){
  vec2 p=(gl_FragCoord.xy-.5*res)/res.y;
  vec3 rd=vec3(p.x/F,(p.y+HORIZON)/F,1.);
  vec3 sk=sky(p), haze=mix(sk,vec3(.80,.91,.985),.6);
  float j=fract(52.9829189*fract(dot(gl_FragCoord.xy,vec2(.06711056,.00583715))));
  float z=1.7*(1.+.03*j); vec4 acc=vec4(0), fr=vec4(0); bool split=false;
  for(int i=0;i<84;i++){
    if(z>17.) break;
    if(!split && z>PLANE){ fr=acc; acc=vec4(0); split=true; }
    if(acc.a>.985){ if(split) break; z=PLANE+.001; continue; }
    vec3 q=rd*z; float s=shape(q), dz=z*.030;
    if(s>-.8){
      float d=density(q,s);
      if(d>0.){
        vec3 l=q+SUN*.34;
        float lit=clamp((d-density(l,shape(l)))*.95+.42,0.,1.);
        vec3 c=mix(vec3(.60,.755,.93),vec3(1.,.988,.965),smoothstep(0.,.85,lit));
        c=mix(c,haze,smoothstep(5.,17.,z)*.85);
        float a=1.-exp(-d*dz*15.);
        acc+=vec4(c*a,a)*(1.-acc.a);
      }
    } else dz*=s<-1.6?3.:1.8;
    z+=dz;
  }
  if(!split){ fr=acc; acc=vec4(0); }
  back=vec4(sk*(1.-acc.a)+acc.rgb,1.); front=fr;
}`;

/** Full resolution: the fox and the wordmark (as exact distance fields), composited between the two cloud layers. */
export const COMPOSE = `#version 300 es
precision highp float;
uniform vec2 res, texel; uniform float cap, lift, zoom, sweep, sweepOn, glow, dim, haze, foxRise, foxShow;
uniform float X[6], rise[6], show[6];
uniform sampler2D back, front, fox; out vec4 o;
const float W=.128, H=W*.5;

float box(vec2 p, vec2 a, vec2 b){ vec2 d=abs(p-(a+b)*.5)-(b-a)*.5; return length(max(d,0.))+min(max(d.x,d.y),0.); }
float band(vec2 p, vec2 a, vec2 b){ vec2 d=normalize(b-a); p-=a; return abs(p.x*d.y-p.y*d.x)-H; }
float slab(float v, float a, float b){ return abs(v-(a+b)*.5)-(b-a)*.5; }
float letter(int i, vec2 p){
  if(i==0){ float w=.80;                                                  // N
    float d=max(max(band(p,vec2(H*1.1,1.),vec2(w-H*1.1,0.)),slab(p.y,0.,1.)),slab(p.x,0.,w));
    return min(d,min(box(p,vec2(0),vec2(W,1)),box(p,vec2(w-W,0),vec2(w,1)))); }
  if(i==1) return min(min(box(p,vec2(0),vec2(W,1)),box(p,vec2(0),vec2(.60,W))),   // E
    min(box(p,vec2(0,1.-W),vec2(.60,1)),box(p,vec2(0,.5-H),vec2(.53,.5+H))));
  if(i==2) return max(min(band(p,vec2(.075,0),vec2(.755,1)),band(p,vec2(.075,1),vec2(.755,0))),slab(p.y,0.,1.)); // X
  if(i==4){ float y0=.455, r=(1.-H-y0)*.5, cx=.635-H-r;                   // R
    vec2 q=p-vec2(cx,y0+r);
    float bowl=q.x>0.?abs(length(q)-r)-H:max(abs(abs(q.y)-r)-H,-p.x);
    float leg=max(band(p,vec2(.30,y0),vec2(.60,0)),slab(p.y,0.,y0));
    return min(min(bowl,leg),box(p,vec2(0),vec2(W,1))); }
  return abs(length(p-vec2(.515,.5))-(.515-H))-H;                         // O
}
vec4 soft(sampler2D s, vec2 u){                                            // hides the low-resolution grain; haze widens it into a gentle blur
  vec4 c=vec4(0); vec2 e=texel*(1.1+4.4*haze);
  for(int i=0;i<12;i++){ float a=float(i)*2.39996; c+=texture(s,u+e*sqrt((float(i)+.5)/12.)*vec2(cos(a),sin(a))); }
  return c/12.; }

void main(){
  vec2 uv=gl_FragCoord.xy/res, p=(gl_FragCoord.xy-.5*res)/cap; p.y-=lift; p/=zoom;
  vec3 c=soft(back,uv).rgb; vec4 f=soft(front,uv);
  c=mix(c,vec3(.225,.470,.750),dim*exp(-dot(p*vec2(.24,.60)+vec2(0,.26),p*vec2(.24,.60)+vec2(0,.26))*1.4)); // a calmer blue behind the words
  vec2 m=(p-vec2(0,1.52-foxRise))/1.72+.5;                                   // the fox above the word, in cap heights
  vec4 k=texture(fox,clamp(m,0.,1.))*foxShow; float halo=length(m-.5);
  c=mix(c,vec3(.90,.96,1.),.46*foxShow*exp(-halo*halo*7.));                 // sunlit air behind it, so its blues stand off the sky
  c=c*(1.-k.a)+k.rgb;
  float px=1./(cap*zoom), cov=0.;
  for(int i=0;i<6;i++){
    vec2 q=p-vec2(X[i],-.5+rise[i]);
    if(show[i]<=0.||q.x<-1.||q.x>2.||abs(q.y-.5)>1.6) continue;
    float d=letter(i,q), b=px+.10*(1.-show[i]);
    cov=max(cov,smoothstep(.5*b,-.5*b,d)*show[i]);
  }
  float s=p.x-sweep, beam=exp(-s*s*1.3)*sweepOn;
  vec2 lamp=p-vec2(X[5]+.515,0.); float r=length(lamp);
  float inner=smoothstep(.515-H,.515-W-.12,r);
  float light=beam*.26*exp(-p.y*p.y*1.8)                                    // light passing over the letters
     +glow*(.70*exp(-r*r*6.)*inner+.16*exp(-r*2.));                         // and coming to rest in the last O
  c=1.-(1.-c)*(1.-vec3(.95,.99,1.)*light);
  vec3 ink=mix(vec3(.84,.915,.99)+.10*p.y,vec3(1.),smoothstep(.7,-.5,s));       // cloud-shaded until the light arrives
  c=mix(c,ink,cov);
  c=c*(1.-f.a)+f.rgb;
  c=mix(c,vec3(.93,.965,1.),.16*haze);
  c+=(fract(52.9829189*fract(dot(gl_FragCoord.xy,vec2(.06711056,.00583715))))-.5)/255.;
  o=vec4(c,1);
}`;
