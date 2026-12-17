#import "VCamV2LoopbackClient.h"
#import <AVFoundation/AVFoundation.h>
#import <string.h>

@interface VCamV2LoopbackClient ()
@property (nonatomic, strong) AVAudioPlayer *silentPlayer;
@property (nonatomic, assign) BOOL keepaliveRunning;
@end

@implementation VCamV2LoopbackClient

+ (NSData *)buildSilentWavOneSecond {
    uint32_t sampleRate = 8000;
    uint32_t dataBytes = sampleRate * 2;
    uint32_t totalBytes = 44 + dataBytes;
    NSMutableData *wav = [NSMutableData dataWithLength:totalBytes];
    uint8_t *b = wav.mutableBytes;
    memcpy(b, "RIFF", 4);
    uint32_t chunkSize = totalBytes - 8;
    memcpy(b + 4, &chunkSize, 4);
    memcpy(b + 8, "WAVEfmt ", 8);
    uint32_t subchunk1 = 16;
    uint16_t audioFmt = 1, channels = 1, bits = 16;
    uint32_t byteRate = sampleRate * 2;
    uint16_t blockAlign = 2;
    memcpy(b + 16, &subchunk1, 4);
    memcpy(b + 20, &audioFmt, 2);
    memcpy(b + 22, &channels, 2);
    memcpy(b + 24, &sampleRate, 4);
    memcpy(b + 28, &byteRate, 4);
    memcpy(b + 32, &blockAlign, 2);
    memcpy(b + 34, &bits, 2);
    memcpy(b + 36, "data", 4);
    memcpy(b + 40, &dataBytes, 4);
    return wav;
}

- (void)startSilentAudioKeepalive {
    if (self.keepaliveRunning) return;
    AVAudioSession *session = [AVAudioSession sharedInstance];
    [session setCategory:AVAudioSessionCategoryPlayback
             withOptions:AVAudioSessionCategoryOptionMixWithOthers
                   error:nil];
    [session setActive:YES error:nil];

    NSData *wav = [VCamV2LoopbackClient buildSilentWavOneSecond];
    self.silentPlayer = [[AVAudioPlayer alloc] initWithData:wav error:nil];
    self.silentPlayer.numberOfLoops = -1;
    self.silentPlayer.volume = 0.0f;
    [self.silentPlayer prepareToPlay];
    self.keepaliveRunning = [self.silentPlayer play];
}

- (void)stopSilentAudioKeepalive {
    [self.silentPlayer stop];
    self.silentPlayer = nil;
    self.keepaliveRunning = NO;
}

- (nullable NSData *)fetchCurrentFrameSyncFromPort:(uint16_t)port {
    NSURL *url = [NSURL URLWithString:[NSString stringWithFormat:@"http://127.0.0.1:%u/api/hook/current.jpg", port]];
    if (!url) return nil;
    return [NSData dataWithContentsOfURL:url];
}

@end
