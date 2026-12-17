#import <Foundation/Foundation.h>

NS_ASSUME_NONNULL_BEGIN

@interface VCamV2LoopbackClient : NSObject

@property (nonatomic, readonly) BOOL keepaliveRunning;

- (void)startSilentAudioKeepalive;
- (void)stopSilentAudioKeepalive;
- (nullable NSData *)fetchCurrentFrameSyncFromPort:(uint16_t)port;

@end

NS_ASSUME_NONNULL_END
