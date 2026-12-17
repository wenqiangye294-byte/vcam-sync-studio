#import "VCamV5AutoSyncAgent.h"

@implementation VCamV5AutoSyncAgent

+ (BOOL)shouldAutoActivateIncomingManifest:(NSDictionary *)manifest
                         previousProductID:(nullable NSString *)prevProductID {
    NSDictionary *prod = [manifest[@"product"] isKindOfClass:[NSDictionary class]] ? manifest[@"product"] : nil;
    NSString *newID = [prod[@"id"] isKindOfClass:[NSString class]] ? prod[@"id"] : @"";
    if (newID.length == 0) {
        return NO;
    }
    if (!prevProductID || prevProductID.length == 0) {
        return YES;
    }
    return ![newID isEqualToString:prevProductID];
}

@end
