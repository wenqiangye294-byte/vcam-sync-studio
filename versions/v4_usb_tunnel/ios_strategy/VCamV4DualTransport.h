#import <Foundation/Foundation.h>

NS_ASSUME_NONNULL_BEGIN

@interface VCamV4DualTransport : NSObject

+ (NSURL *)preferredSyncURLWithUSBPort:(uint16_t)usbPort
                              wifiHost:(NSString *)wifiHost
                              wifiPort:(uint16_t)wifiPort
                                  path:(NSString *)path;

@end

NS_ASSUME_NONNULL_END
